# Copyright 2025 ApeCloud, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for chapter body persistence and Document synchronization (M1.3).

These tests exercise the consistency guarantees required by the design:

1. object-store read/write (content-addressed, ``created`` flag);
2. version saving (body persisted, current revision promoted, mirror Document
   created);
3. Document synchronization (one Document per chapter, updated in place);
4. index failure recovery (re-queue + retry of a lagging chapter);
5. concurrent editing (a stale editor/sync can never overwrite a newer body).

They run on in-memory SQLite. The object store, the repository/session and the
sync service are all injected with the test session so nothing touches the
process-wide engine. Because SQLite ignores ``SELECT ... FOR UPDATE`` and the
partial unique index, the *real* concurrency semantics are additionally covered
by ``tests/integration_test/novel/test_novel_postgres.py``; here we assert the
deterministic CAS/lock-guard branches directly.
"""

import json

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from aperag.db.models import (
    Base,
    Collection,
    CollectionStatus,
    CollectionType,
    Document,
    DocumentIndex,
    DocumentIndexStatus,
    DocumentStatus,
    UserQuota,
)
from aperag.exceptions import NovelConcurrentModificationException
from aperag.novel.content_store import NovelContentStore
from aperag.novel.diff import sha256_hex
from aperag.novel.models import DocumentSyncStatus
from aperag.objectstore.local import AsyncLocal, LocalConfig
from aperag.service.chapter_document_sync_service import (
    ChapterDocumentSyncService,
    document_name_for_chapter,
)
from aperag.service.chapter_revision_service import ChapterRevisionService
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_project_service import NovelProjectService

SYNC_TABLES = [
    "novel_project",
    "novel_volume",
    "novel_chapter",
    "chapter_revision",
    "novel_import_job",
    # Saving a body revision now enqueues its invalidation job in the same
    # transaction (M2.7.5a), so the table must exist here too.
    "novel_knowledge_invalidation_job",
    # The mirror Document lives in the core ApeRAG tables.
    "collection",
    "document",
    "document_index",
    # Creating a mirror Document consumes the same quotas as a regular upload.
    "user_quota",
]


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


@pytest_asyncio.fixture
async def sync_engine():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    tables = [Base.metadata.tables[name] for name in SYNC_TABLES]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables))
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def sync_session(sync_engine):
    async with AsyncSession(sync_engine, expire_on_commit=False) as session:
        try:
            yield session
        finally:
            await session.rollback()


@pytest.fixture
def content_store(tmp_path):
    return NovelContentStore(store=AsyncLocal(LocalConfig(root_dir=str(tmp_path))))


@pytest.fixture(autouse=True)
def _no_index_trigger(monkeypatch):
    """Keep the tests hermetic: never publish to the Celery broker."""
    monkeypatch.setattr(
        "aperag.service.chapter_document_sync_service._trigger_index_reconciliation",
        lambda: None,
    )


@pytest.fixture
def project_service(sync_session):
    return NovelProjectService(session=sync_session)


@pytest.fixture
def chapter_service(sync_session):
    return NovelChapterService(session=sync_session)


@pytest.fixture
def sync_service(sync_session, content_store):
    return ChapterDocumentSyncService(session=sync_session, content_store=content_store)


@pytest.fixture
def revision_service(sync_session, content_store, sync_service):
    return ChapterRevisionService(session=sync_session, content_store=content_store, document_sync_service=sync_service)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


async def _add_collection(session, user_id="user1"):
    collection = Collection(
        title="Novel Collection",
        user=user_id,
        status=CollectionStatus.ACTIVE,
        type=CollectionType.DOCUMENT,
        config="{}",
    )
    session.add(collection)
    await session.flush()
    return collection


async def _seed_quota(session, user_id):
    """Give ``user_id`` generous quotas so mirror-Document creation is allowed.

    The sync path routes Document creation through the same quota check as a
    regular upload, which requires an existing ``user_quota`` row.
    """
    for key in ("max_document_count", "max_document_count_per_collection"):
        session.add(UserQuota(user=user_id, key=key, quota_limit=10_000, current_usage=0))
    await session.flush()


async def _make_project(session, project_service, *, with_collection=True, user_id="user1"):
    await _seed_quota(session, user_id)
    collection = await _add_collection(session, user_id) if with_collection else None
    project = await project_service.create_project(
        user_id=user_id,
        title="Novel",
        collection_id=collection.id if collection else None,
        # ``with_collection=False`` models a legacy project without a knowledge
        # base (the service creates a dedicated collection by default).
        with_dedicated_collection=with_collection,
    )
    return project, collection


async def _get_document(session, collection_id, chapter_id, content_format="markdown"):
    name = document_name_for_chapter(chapter_id, content_format)
    stmt = select(Document).where(Document.collection_id == collection_id, Document.name == name)
    return (await session.execute(stmt)).scalars().first()


async def _document_indexes(session, document_id):
    stmt = select(DocumentIndex).where(DocumentIndex.document_id == document_id)
    return list((await session.execute(stmt)).scalars().all())


async def _count_documents(session):
    return await session.scalar(select(func.count(Document.id)))


# --------------------------------------------------------------------------- #
# 1. Version saving + Document creation
# --------------------------------------------------------------------------- #


async def test_save_revision_persists_body_and_creates_document(
    sync_session, project_service, chapter_service, revision_service, content_store
):
    project, collection = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    rev = await revision_service.save_revision(chapter.id, "user1", "Chapter one body")

    # Body is durably stored, content-addressed.
    expected_path = content_store.build_path(project.id, chapter.id, sha256_hex("Chapter one body"), "markdown")
    assert rev.content_hash == sha256_hex("Chapter one body")
    assert rev.content_path == expected_path
    assert await content_store.load_content(rev.content_path) == "Chapter one body"

    # The chapter points at the new revision and reports a successful sync.
    await sync_session.refresh(chapter)
    assert chapter.current_revision_id == rev.id
    assert chapter.document_sync_status == DocumentSyncStatus.SYNCED
    assert chapter.document_synced_revision_id == rev.id
    assert chapter.document_sync_error is None
    assert chapter.document_id is not None

    # Exactly one mirror Document, pointing at the revision's object.
    document = await _get_document(sync_session, collection.id, chapter.id)
    assert document is not None
    assert document.id == chapter.document_id
    assert document.content_hash == rev.content_hash
    assert document.status == DocumentStatus.PENDING
    metadata = json.loads(document.doc_metadata)
    assert metadata["object_path"] == rev.content_path
    assert metadata["revision_id"] == rev.id
    assert metadata["chapter_id"] == chapter.id

    indexes = await _document_indexes(sync_session, document.id)
    assert indexes, "sync must schedule index builds"
    assert all(idx.status == DocumentIndexStatus.PENDING for idx in indexes)


# --------------------------------------------------------------------------- #
# 2. Duplicate submission (same content hash produces no new version)
# --------------------------------------------------------------------------- #


async def test_duplicate_body_creates_no_new_revision_or_index(
    sync_session, project_service, chapter_service, revision_service
):
    project, collection = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    rev1 = await revision_service.save_revision(chapter.id, "user1", "same body")
    document = await _get_document(sync_session, collection.id, chapter.id)
    first_indexes = await _document_indexes(sync_session, document.id)
    first_versions = sorted(idx.version for idx in first_indexes)

    same = await revision_service.save_revision(chapter.id, "user1", "same body")

    assert same.id == rev1.id
    assert await revision_service.db_ops.count_chapter_revisions(chapter.id) == 1

    # Re-submitting identical content must not re-trigger an index update.
    refreshed_indexes = await _document_indexes(sync_session, document.id)
    assert sorted(idx.version for idx in refreshed_indexes) == first_versions


# --------------------------------------------------------------------------- #
# 3. Document synchronization updates one Document in place
# --------------------------------------------------------------------------- #


async def test_resync_updates_same_document_in_place(sync_session, project_service, chapter_service, revision_service):
    project, collection = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    rev1 = await revision_service.save_revision(chapter.id, "user1", "body v1")
    doc1 = await _get_document(sync_session, collection.id, chapter.id)

    rev2 = await revision_service.save_revision(chapter.id, "user1", "body v2", base_revision_id=rev1.id)
    doc2 = await _get_document(sync_session, collection.id, chapter.id)

    # Same Document row (stable name), body pointer advanced to rev2.
    assert doc2.id == doc1.id
    assert doc2.content_hash == rev2.content_hash
    assert doc2.content_hash != rev1.content_hash
    assert await _count_documents(sync_session) == 1

    await sync_session.refresh(chapter)
    assert chapter.document_synced_revision_id == rev2.id
    assert chapter.document_sync_status == DocumentSyncStatus.SYNCED


# --------------------------------------------------------------------------- #
# 4. Index failure recovery
# --------------------------------------------------------------------------- #


async def test_retry_document_indexes_requeues_failed_index(
    sync_session, project_service, chapter_service, revision_service, sync_service
):
    project, collection = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")
    await revision_service.save_revision(chapter.id, "user1", "body")

    document = await _get_document(sync_session, collection.id, chapter.id)
    indexes = await _document_indexes(sync_session, document.id)
    # Simulate an index task that ran and failed.
    for idx in indexes:
        idx.status = DocumentIndexStatus.FAILED
    await sync_session.flush()
    versions_before = {idx.index_type: idx.version for idx in indexes}

    result = await sync_service.retry_chapter_document_indexes(chapter.id, "user1")
    assert result["retriggered"] is True

    requeued = await _document_indexes(sync_session, document.id)
    assert all(idx.status == DocumentIndexStatus.PENDING for idx in requeued)
    # Re-queueing bumps the version so the reconciler picks it up again.
    for idx in requeued:
        assert idx.version == versions_before[idx.index_type] + 1


async def test_failed_sync_marks_chapter_and_retry_recovers(
    sync_session, project_service, chapter_service, revision_service, sync_service
):
    # Project without a dedicated collection: the body saves but the Document
    # cannot be mirrored yet.
    project, _ = await _make_project(sync_session, project_service, with_collection=False)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    rev = await revision_service.save_revision(chapter.id, "user1", "body v1")

    # The revision is never lost, and the drift is recorded (retryable).
    assert await revision_service.db_ops.count_chapter_revisions(chapter.id) == 1
    await sync_session.refresh(chapter)
    assert chapter.current_revision_id == rev.id
    assert chapter.document_sync_status == DocumentSyncStatus.FAILED
    assert chapter.document_sync_error is not None
    assert chapter.document_id is None
    assert await _count_documents(sync_session) == 0

    # Once the collection exists, the explicit retry syncs the lagging chapter.
    collection = await _add_collection(sync_session, "user1")
    await project_service.update_project(project.id, "user1", collection_id=collection.id)

    summary = await sync_service.retry_pending_sync(project.id, "user1")
    assert summary["synced"] == 1
    assert summary["failed"] == 0

    await sync_session.refresh(chapter)
    assert chapter.document_sync_status == DocumentSyncStatus.SYNCED
    assert chapter.document_synced_revision_id == rev.id
    assert await _get_document(sync_session, collection.id, chapter.id) is not None


async def test_pending_sync_list_only_returns_lagging_chapters(
    sync_session, project_service, chapter_service, revision_service, sync_service
):
    project, _ = await _make_project(sync_session, project_service, with_collection=False)
    lagging = await chapter_service.create_chapter(project.id, "user1", title="Lagging")
    await revision_service.save_revision(lagging.id, "user1", "body")

    pending = await revision_service.db_ops.list_novel_chapters_pending_document_sync(project.id)
    assert [c.id for c in pending] == [lagging.id]


# --------------------------------------------------------------------------- #
# 5. Concurrent editing
# --------------------------------------------------------------------------- #


async def test_stale_sync_cannot_overwrite_newer_revision(
    sync_session, project_service, chapter_service, revision_service, sync_service
):
    project, collection = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    rev1 = await revision_service.save_revision(chapter.id, "user1", "body v1")
    rev2 = await revision_service.save_revision(chapter.id, "user1", "body v2", base_revision_id=rev1.id)

    # A late sync carrying the old revision must be dropped, not applied.
    stale_result = await sync_service.sync_chapter_document(chapter.id, "user1", revision=rev1, raise_on_failure=False)
    assert stale_result is None

    document = await _get_document(sync_session, collection.id, chapter.id)
    assert document.content_hash == rev2.content_hash
    assert await _count_documents(sync_session) == 1


async def test_upsert_rejects_stale_revision_directly(sync_session, project_service, chapter_service, revision_service):
    project, collection = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    rev1 = await revision_service.save_revision(chapter.id, "user1", "body v1")
    rev2 = await revision_service.save_revision(chapter.id, "user1", "body v2", base_revision_id=rev1.id)

    stale = await revision_service.db_ops.upsert_chapter_document(
        chapter_id=chapter.id,
        project_id=project.id,
        revision_id=rev1.id,  # no longer the current revision
        user="user1",
        collection_id=collection.id,
        document_name=document_name_for_chapter(chapter.id),
        content_hash=rev1.content_hash,
        size=1,
        object_path=rev1.content_path,
        metadata=json.dumps({"object_path": rev1.content_path}),
    )
    assert stale is None

    document = await _get_document(sync_session, collection.id, chapter.id)
    assert document.content_hash == rev2.content_hash


async def test_save_revision_rejects_stale_base(sync_session, project_service, chapter_service, revision_service):
    project, _ = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")
    rev1 = await revision_service.save_revision(chapter.id, "user1", "body v1")
    await revision_service.save_revision(chapter.id, "user1", "body v2", base_revision_id=rev1.id)

    with pytest.raises(NovelConcurrentModificationException):
        await revision_service.save_revision(chapter.id, "user1", "body v3", base_revision_id=rev1.id)


# --------------------------------------------------------------------------- #
# 6. Object-store / DB failure compensation
# --------------------------------------------------------------------------- #


async def test_failed_db_write_leaves_orphan_reclaimed_by_gc(
    sync_session, project_service, chapter_service, revision_service, sync_service, content_store, monkeypatch
):
    project, _ = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    async def _boom(*args, **kwargs):
        raise RuntimeError("database unavailable")

    # The body object is written first; the DB transaction then fails and no
    # revision row is persisted. The object is deliberately left in place:
    # inline deletion would race with a concurrent writer that reuses the same
    # content-addressed path, so the GC sweep is the crash-safe backstop.
    monkeypatch.setattr(revision_service.db_ops, "create_chapter_revision_atomic", _boom)

    with pytest.raises(RuntimeError):
        await revision_service.save_revision(chapter.id, "user1", "orphan body")

    orphan_path = content_store.build_path(project.id, chapter.id, sha256_hex("orphan body"), "markdown")
    assert await revision_service.db_ops.count_chapter_revisions(chapter.id) == 0
    assert await content_store.content_exists(orphan_path) is True

    result = await sync_service.gc_orphan_contents(project.id)
    assert result["deleted"] == 1
    assert await content_store.content_exists(orphan_path) is False


async def test_gc_keeps_object_reused_by_a_committed_revision(
    sync_session, project_service, chapter_service, revision_service, sync_service, content_store, monkeypatch
):
    """A failed writer must never let the GC delete a live revision's body.

    Both writers target the same content-addressed path (identical chapter and
    body). The first write fails at the DB layer but leaves the object behind;
    the second write commits a revision that references that very object. The GC
    must therefore keep it.
    """
    project, _ = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    original = revision_service.db_ops.create_chapter_revision_atomic
    fail_writes = {"on": True}

    async def _maybe_boom(*args, **kwargs):
        if fail_writes["on"]:
            raise RuntimeError("database unavailable")
        return await original(*args, **kwargs)

    monkeypatch.setattr(revision_service.db_ops, "create_chapter_revision_atomic", _maybe_boom)

    with pytest.raises(RuntimeError):
        await revision_service.save_revision(chapter.id, "user1", "shared body")

    fail_writes["on"] = False
    rev = await revision_service.save_revision(chapter.id, "user1", "shared body")
    assert rev.content_path == content_store.build_path(project.id, chapter.id, sha256_hex("shared body"), "markdown")

    result = await sync_service.gc_orphan_contents(project.id)
    assert result["deleted"] == 0
    assert await content_store.content_exists(rev.content_path) is True


async def test_gc_removes_only_unreferenced_objects(
    sync_session, project_service, chapter_service, revision_service, sync_service, content_store
):
    project, collection = await _make_project(sync_session, project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")
    rev = await revision_service.save_revision(chapter.id, "user1", "referenced body")

    # A stray object left behind by a crashed writer.
    orphan_path = content_store.build_path(project.id, chapter.id, "deadbeef", "markdown")
    await content_store.store.put(orphan_path, b"orphan")

    result = await sync_service.gc_orphan_contents(project.id)

    assert result["deleted"] == 1
    assert await content_store.content_exists(orphan_path) is False
    assert await content_store.content_exists(rev.content_path) is True


async def test_gc_scoped_to_user_only_touches_owned_projects(
    sync_session, project_service, chapter_service, sync_service, content_store
):
    mine, _ = await _make_project(sync_session, project_service, user_id="user1")
    theirs, _ = await _make_project(sync_session, project_service, user_id="user2")
    my_chapter = await chapter_service.create_chapter(mine.id, "user1", title="Mine")
    their_chapter = await chapter_service.create_chapter(theirs.id, "user2", title="Theirs")

    my_orphan = content_store.build_path(mine.id, my_chapter.id, "aaaa", "markdown")
    their_orphan = content_store.build_path(theirs.id, their_chapter.id, "bbbb", "markdown")
    await content_store.store.put(my_orphan, b"mine")
    await content_store.store.put(their_orphan, b"theirs")

    # A user-scoped sweep must not reach another tenant's objects.
    result = await sync_service.gc_orphan_contents(user_id="user1")

    assert result["user_id"] == "user1"
    assert result["deleted"] == 1
    assert await content_store.content_exists(my_orphan) is False
    assert await content_store.content_exists(their_orphan) is True
