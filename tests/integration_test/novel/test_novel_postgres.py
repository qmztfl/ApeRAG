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

"""PostgreSQL integration tests for the novel module.

These target behaviour that only a real PostgreSQL provides:

- the partial unique index that lets a soft-deleted chapter number be reused;
- ``SELECT ... FOR UPDATE`` serialising concurrent revision writes;
- the deferred circular foreign key between chapter and revision.

Everything is skipped when no PostgreSQL is reachable.
"""

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.models import Document
from aperag.db.ops import AsyncDatabaseOps
from aperag.exceptions import NovelChapterNumberConflictException
from aperag.novel.content_store import NovelContentStore
from aperag.novel.models import (
    ChapterRevision,
    ImportJobStatus,
    NovelChapter,
    NovelProject,
    RevisionSourceType,
)
from aperag.novel.repositories import (
    REVISION_WRITE_CONFLICT,
    REVISION_WRITE_CREATED,
    REVISION_WRITE_NOT_FOUND,
)
from aperag.objectstore.local import AsyncLocal, LocalConfig
from aperag.service.chapter_document_sync_service import (
    ChapterDocumentSyncService,
    document_name_for_chapter,
)
from aperag.service.chapter_revision_service import ChapterRevisionService
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_import_service import NovelImportService
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_volume_service import NovelVolumeService

pytestmark = pytest.mark.integration


async def _seed_chapter(pg_engine, user_id):
    """Create a project + chapter with a dedicated session and commit."""
    async with AsyncSession(pg_engine, expire_on_commit=False) as session:
        ops = AsyncDatabaseOps(session)
        project = await ops.create_novel_project(NovelProject(user_id=user_id, title="Integration Novel"))
        chapter = await ops.create_novel_chapter(
            NovelChapter(project_id=project.id, chapter_number=1, title="Chapter 1")
        )
        await session.commit()
        return project.id, chapter.id


def _revision_factory(project_id, chapter_id, content_hash):
    def _factory(revision_number):
        return ChapterRevision(
            revision_number=revision_number,
            content_hash=content_hash,
            content_path=f"novel/{project_id}/{chapter_id}/{content_hash}.md",
            content_format="markdown",
            word_count=1,
            source_type=RevisionSourceType.MANUAL,
        )

    return _factory


# --------------------------------------------------------------------------- #
# End-to-end flow through the production (session-less) services
# --------------------------------------------------------------------------- #


async def test_full_novel_flow_on_postgres(pg_engine, pg_user, tmp_path):
    project_service = NovelProjectService()
    volume_service = NovelVolumeService()
    chapter_service = NovelChapterService()
    import_service = NovelImportService()
    content_store = NovelContentStore(store=AsyncLocal(LocalConfig(root_dir=str(tmp_path))))
    revision_service = ChapterRevisionService(content_store=content_store)

    project = await project_service.create_project(user_id=pg_user, title="Integration Novel")
    volume = await volume_service.create_volume(project.id, pg_user, title="Volume 1")
    chapter = await chapter_service.create_chapter(project.id, pg_user, title="Chapter 1", volume_id=volume.id)

    rev1 = await revision_service.save_revision(chapter.id, pg_user, "first body")
    assert rev1.revision_number == 1

    # Unchanged content is not versioned twice.
    same = await revision_service.save_revision(chapter.id, pg_user, "first body")
    assert same.id == rev1.id

    rev2 = await revision_service.save_revision(chapter.id, pg_user, "second body", base_revision_id=rev1.id)
    assert rev2.revision_number == 2

    restored = await revision_service.rollback_to_revision(chapter.id, pg_user, rev1.id)
    assert restored.revision_number == 3
    assert restored.source_type == RevisionSourceType.RESTORE
    assert await revision_service.get_current_content(chapter.id, pg_user) == "first body"

    diff = await revision_service.diff_revisions(rev1.id, rev2.id, pg_user)
    assert diff["changed"] is True
    assert "second body" in diff["unified_diff"]

    job = await import_service.create_import_job(project.id, pg_user, source_filename="a.txt", source_format="txt")
    done = await import_service.complete_import_job(job.id, pg_user, {"chapters": 1})
    assert done.status == ImportJobStatus.COMPLETED

    # Soft deleting the chapter keeps the immutable history.
    await chapter_service.delete_chapter(chapter.id, pg_user)
    stored = await revision_service.db_ops.get_chapter_revision(rev2.id)
    assert stored is not None and stored.id == rev2.id


# --------------------------------------------------------------------------- #
# Partial unique index (active-only chapter numbers)
# --------------------------------------------------------------------------- #


async def test_soft_deleted_chapter_number_is_reusable(pg_engine, pg_user):
    project_service = NovelProjectService()
    chapter_service = NovelChapterService()

    project = await project_service.create_project(user_id=pg_user, title="Partial Index")
    first = await chapter_service.create_chapter(project.id, pg_user, title="C1")
    assert first.chapter_number == 1

    # A second *active* chapter with the same number violates the partial index.
    with pytest.raises(NovelChapterNumberConflictException):
        await chapter_service.create_chapter(project.id, pg_user, title="dup", chapter_number=1)

    await chapter_service.delete_chapter(first.id, pg_user)

    # The number is free again once the first chapter is soft deleted.
    reused = await chapter_service.create_chapter(project.id, pg_user, title="C1 again", chapter_number=1)
    assert reused.chapter_number == 1


# --------------------------------------------------------------------------- #
# Row lock + compare-and-swap under real concurrency
# --------------------------------------------------------------------------- #


async def test_concurrent_revision_writes_are_serialized(pg_engine, pg_user):
    project_id, chapter_id = await _seed_chapter(pg_engine, pg_user)

    async def _write(content_hash: str) -> str:
        async with AsyncSession(pg_engine, expire_on_commit=False) as session:
            ops = AsyncDatabaseOps(session)
            result = await ops.create_chapter_revision_atomic(
                chapter_id,
                project_id,
                _revision_factory(project_id, chapter_id, content_hash),
                content_hash,
                None,
            )
            await session.commit()
            return result.status

    # Two writers race with the same expected base (None). The row lock makes
    # them run one after another; the loser is rejected instead of silently
    # overwriting.
    statuses = await asyncio.gather(_write("hash-a"), _write("hash-b"))
    assert sorted(statuses) == sorted([REVISION_WRITE_CREATED, REVISION_WRITE_CONFLICT])

    async with AsyncSession(pg_engine, expire_on_commit=False) as session:
        ops = AsyncDatabaseOps(session)
        assert await ops.count_chapter_revisions(chapter_id) == 1


async def test_atomic_write_rejects_wrong_project(pg_engine, pg_user):
    _project_id, chapter_id = await _seed_chapter(pg_engine, pg_user)

    async with AsyncSession(pg_engine, expire_on_commit=False) as session:
        ops = AsyncDatabaseOps(session)
        result = await ops.create_chapter_revision_atomic(chapter_id, "np-does-not-exist", lambda n: None, "hash", None)
        assert result.status == REVISION_WRITE_NOT_FOUND


# --------------------------------------------------------------------------- #
# Document synchronization end to end
# --------------------------------------------------------------------------- #


async def test_document_sync_end_to_end(pg_engine, pg_collection, pg_user, tmp_path):
    project_service = NovelProjectService()
    chapter_service = NovelChapterService()
    content_store = NovelContentStore(store=AsyncLocal(LocalConfig(root_dir=str(tmp_path))))
    sync_service = ChapterDocumentSyncService(content_store=content_store)
    revision_service = ChapterRevisionService(content_store=content_store, document_sync_service=sync_service)

    project = await project_service.create_project(user_id=pg_user, title="Doc Sync", collection_id=pg_collection)
    chapter = await chapter_service.create_chapter(project.id, pg_user, title="C1")
    document_name = document_name_for_chapter(chapter.id)

    rev1 = await revision_service.save_revision(chapter.id, pg_user, "first body")

    async with AsyncSession(pg_engine, expire_on_commit=False) as session:
        document = (
            (
                await session.execute(
                    select(Document).where(Document.collection_id == pg_collection, Document.name == document_name)
                )
            )
            .scalars()
            .first()
        )
        assert document is not None
        assert document.content_hash == rev1.content_hash
        document_id = document.id

    # A second revision rewrites the *same* mirror Document in place.
    rev2 = await revision_service.save_revision(chapter.id, pg_user, "second body", base_revision_id=rev1.id)

    async with AsyncSession(pg_engine, expire_on_commit=False) as session:
        documents = (
            (await session.execute(select(Document).where(Document.collection_id == pg_collection))).scalars().all()
        )
        assert len(documents) == 1
        assert documents[0].id == document_id
        assert documents[0].content_hash == rev2.content_hash

    # A late sync carrying the superseded revision is dropped by the row-lock check.
    stale = await sync_service.sync_chapter_document(chapter.id, pg_user, revision=rev1, raise_on_failure=False)
    assert stale is None

    async with AsyncSession(pg_engine, expire_on_commit=False) as session:
        documents = (
            (await session.execute(select(Document).where(Document.collection_id == pg_collection))).scalars().all()
        )
        assert len(documents) == 1
        assert documents[0].content_hash == rev2.content_hash
