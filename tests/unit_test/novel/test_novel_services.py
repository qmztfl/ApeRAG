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

"""Unit tests for the novel service layer (in-memory SQLite).

The services are constructed with an injected ``AsyncSession`` (the
``novel_session`` fixture) so every call shares one transaction-capable session.
Chapter bodies use a :class:`NovelContentStore` backed by a temporary local
object store, so no network is required.
"""

import pytest

from aperag.db.models import Collection, CollectionStatus, CollectionType
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelChapterNumberConflictException,
    NovelCollectionAlreadyLinkedException,
    NovelConcurrentModificationException,
    NovelImportJobNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelRevisionNotFoundException,
    NovelVolumeNotFoundException,
    NovelVolumeNumberConflictException,
    ValidationException,
)
from aperag.novel.content_store import NovelContentStore
from aperag.novel.diff import count_words
from aperag.novel.models import ImportJobStatus, NovelProjectStatus, RevisionSourceType
from aperag.objectstore.local import AsyncLocal, LocalConfig
from aperag.service.chapter_document_sync_service import ChapterDocumentSyncService
from aperag.service.chapter_revision_service import ChapterRevisionService
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_import_service import NovelImportService
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_volume_service import NovelVolumeService

# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture
def content_store(tmp_path):
    return NovelContentStore(store=AsyncLocal(LocalConfig(root_dir=str(tmp_path))))


@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


@pytest.fixture
def volume_service(novel_session):
    return NovelVolumeService(session=novel_session)


@pytest.fixture
def chapter_service(novel_session):
    return NovelChapterService(session=novel_session)


@pytest.fixture
def revision_service(novel_session, content_store):
    # Bind the sync service to the same session so revision writes stay inside
    # the test database (the default singleton talks to the process-wide engine).
    sync_service = ChapterDocumentSyncService(session=novel_session, content_store=content_store)
    return ChapterRevisionService(
        session=novel_session, content_store=content_store, document_sync_service=sync_service
    )


@pytest.fixture
def import_service(novel_session):
    return NovelImportService(session=novel_session)


async def _make_project(project_service, user_id="user1", title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _add_collection(
    session, collection_id, user_id="user1", *, status=CollectionStatus.ACTIVE, ctype=CollectionType.DOCUMENT
):
    collection = Collection(
        id=collection_id,
        title=f"Collection {collection_id}",
        user=user_id,
        status=status,
        type=ctype,
        config="{}",
    )
    session.add(collection)
    await session.flush()
    return collection


# --------------------------------------------------------------------------- #
# Project service
# --------------------------------------------------------------------------- #


async def test_project_create_get_and_ownership(project_service):
    project = await project_service.create_project(user_id="user1", title="My Novel")
    assert project.id.startswith("np")
    assert project.title == "My Novel"
    assert project.settings == {}

    fetched = await project_service.get_project(project.id, "user1")
    assert fetched.id == project.id

    # A non-owner must not see the project.
    with pytest.raises(NovelProjectNotFoundException):
        await project_service.get_project(project.id, "user2")


async def test_project_create_requires_title(project_service):
    with pytest.raises(ValidationException):
        await project_service.create_project(user_id="user1", title="   ")


async def test_project_update_and_soft_delete(project_service):
    project = await _make_project(project_service)

    updated = await project_service.update_project(project.id, "user1", title="Renamed", genre="scifi")
    assert updated.title == "Renamed"
    assert updated.genre == "scifi"

    await project_service.delete_project(project.id, "user1")
    with pytest.raises(NovelProjectNotFoundException):
        await project_service.get_project(project.id, "user1")

    # Deleting again reports not found.
    with pytest.raises(NovelProjectNotFoundException):
        await project_service.delete_project(project.id, "user1")


async def test_project_create_validates_and_trims_title(project_service):
    project = await project_service.create_project("user1", "  Alpha  ")

    assert project.title == "Alpha"
    assert project.description is None
    assert project.genre is None
    assert project.settings == {}
    assert project.status in ("DRAFT", NovelProjectStatus.DRAFT)

    with pytest.raises(ValidationException):
        await project_service.create_project("user1", "   ")


async def test_project_patch_updates_selected_fields(project_service):
    project = await project_service.create_project(
        "user1",
        "Alpha",
        description="Old",
        genre="fantasy",
        settings={"tone": "dark"},
    )

    updated = await project_service.patch_project(project.id, "user1", {"description": None})

    assert updated.description is None
    assert updated.title == "Alpha"
    assert updated.genre == "fantasy"
    assert updated.settings == {"tone": "dark"}

    retitled = await project_service.patch_project(project.id, "user1", {"title": "  Beta  "})
    assert retitled.title == "Beta"
    assert retitled.description is None

    for values in ({"title": "   "}, {"title": None}, {"status": "ACTIVE"}):
        with pytest.raises(ValidationException):
            await project_service.patch_project(project.id, "user1", values)

    with pytest.raises(NovelProjectNotFoundException):
        await project_service.patch_project("np-missing", "user1", {"title": "X"})
    with pytest.raises(NovelProjectNotFoundException):
        await project_service.patch_project(project.id, "user2", {"title": "X"})


async def test_project_list_page_metadata_and_validation(project_service):
    empty = await project_service.list_projects_page("user1")
    assert empty.items == []
    assert empty.total == 0
    assert empty.total_pages == 1
    assert empty.has_next is False
    assert empty.has_prev is False

    for title in ("A", "B", "C", "D", "E"):
        await _make_project(project_service, title=title)

    middle = await project_service.list_projects_page("user1", page=2, page_size=2)
    assert middle.total == 5
    assert middle.page == 2
    assert middle.page_size == 2
    assert middle.total_pages == 3
    assert middle.has_prev is True
    assert middle.has_next is True
    assert len(middle.items) == 2

    last = await project_service.list_projects_page("user1", page=3, page_size=2)
    assert len(last.items) == 1
    assert last.has_next is False
    assert last.has_prev is True

    beyond = await project_service.list_projects_page("user1", page=4, page_size=2)
    assert beyond.items == []
    assert beyond.total_pages == 3

    for kwargs in ({"page": 0}, {"page_size": 0}, {"page_size": 101}, {"status": "BOGUS"}):
        with pytest.raises(ValidationException):
            await project_service.list_projects_page("user1", **kwargs)


async def test_project_list_page_status_filter(project_service):
    draft = await _make_project(project_service, title="Draft")
    active = await _make_project(project_service, title="Active")
    await project_service.update_project(active.id, "user1", status=NovelProjectStatus.ACTIVE)

    page = await project_service.list_projects_page("user1", status=NovelProjectStatus.ACTIVE)
    assert page.total == 1
    assert page.items[0].id == active.id

    draft_page = await project_service.list_projects_page("user1", status="DRAFT")
    assert draft_page.total == 1
    assert draft_page.items[0].id == draft.id


async def test_project_list_and_collection_uniqueness(project_service, novel_session):
    await _make_project(project_service, title="A")
    await _make_project(project_service, title="B")

    items, total = await project_service.list_projects("user1")
    assert total == 2
    assert {p.title for p in items} == {"A", "B"}

    await _add_collection(novel_session, "col1")
    linked = await project_service.create_project(user_id="user1", title="C", collection_id="col1")
    assert linked.collection_id == "col1"

    with pytest.raises(NovelCollectionAlreadyLinkedException):
        await project_service.create_project(user_id="user1", title="D", collection_id="col1")


async def test_project_update_collection_rejects_duplicate(project_service, novel_session):
    await _add_collection(novel_session, "col1")
    await _add_collection(novel_session, "col2")
    first = await project_service.create_project(user_id="user1", title="A", collection_id="col1")
    second = await project_service.create_project(user_id="user1", title="B", collection_id="col2")

    # Pointing the second project at the first project's collection must fail.
    with pytest.raises(NovelCollectionAlreadyLinkedException):
        await project_service.update_project(second.id, "user1", collection_id="col1")

    # Re-pointing the first project at its own collection is a no-op.
    same = await project_service.update_project(first.id, "user1", collection_id="col1")
    assert same.collection_id == "col1"


async def test_project_cannot_link_missing_or_foreign_collection(project_service, novel_session):
    # A collection owned by another user must be indistinguishable from missing.
    await _add_collection(novel_session, "col-other", user_id="user2")
    with pytest.raises(NovelInvalidOperationException):
        await project_service.create_project(user_id="user1", title="X", collection_id="col-other")
    with pytest.raises(NovelInvalidOperationException):
        await project_service.create_project(user_id="user1", title="Y", collection_id="col-missing")


async def test_project_rejects_non_document_or_inactive_collection(project_service, novel_session):
    await _add_collection(novel_session, "col-chat", ctype=CollectionType.CHAT)
    await _add_collection(novel_session, "col-inactive", status=CollectionStatus.INACTIVE)

    with pytest.raises(NovelInvalidOperationException):
        await project_service.create_project(user_id="user1", title="A", collection_id="col-chat")
    with pytest.raises(NovelInvalidOperationException):
        await project_service.create_project(user_id="user1", title="B", collection_id="col-inactive")


# --------------------------------------------------------------------------- #
# Volume service
# --------------------------------------------------------------------------- #


async def test_volume_lifecycle_and_ownership(project_service, volume_service):
    project = await _make_project(project_service)

    v1 = await volume_service.create_volume(project.id, "user1", title="Vol 1")
    v2 = await volume_service.create_volume(project.id, "user1", title="Vol 2")
    assert v1.volume_number == 1
    assert v2.volume_number == 2

    with pytest.raises(NovelVolumeNumberConflictException):
        await volume_service.create_volume(project.id, "user1", title="Dup", volume_number=1)

    # A non-owner cannot create volumes.
    with pytest.raises(NovelProjectNotFoundException):
        await volume_service.create_volume(project.id, "user2", title="Nope")

    listed = await volume_service.list_volumes(project.id, "user1")
    assert [v.id for v in listed] == [v1.id, v2.id]

    updated = await volume_service.update_volume(v1.id, "user1", title="Renamed")
    assert updated.title == "Renamed"

    # A non-owner cannot read a volume.
    with pytest.raises(NovelProjectNotFoundException):
        await volume_service.get_volume(v1.id, "user2")


async def test_volume_update_number_conflict(project_service, volume_service):
    project = await _make_project(project_service)
    v1 = await volume_service.create_volume(project.id, "user1", title="Vol 1")
    await volume_service.create_volume(project.id, "user1", title="Vol 2")

    with pytest.raises(NovelVolumeNumberConflictException):
        await volume_service.update_volume(v1.id, "user1", volume_number=2)

    # Re-assigning the same number is a no-op.
    same = await volume_service.update_volume(v1.id, "user1", volume_number=1)
    assert same.volume_number == 1


async def test_volume_reorder_and_delete(project_service, volume_service):
    project = await _make_project(project_service)
    v1 = await volume_service.create_volume(project.id, "user1", title="Vol 1")
    v2 = await volume_service.create_volume(project.id, "user1", title="Vol 2")

    count = await volume_service.reorder_volumes(project.id, "user1", [v2.id, v1.id])
    assert count == 2
    reordered = await volume_service.list_volumes(project.id, "user1")
    assert [v.id for v in reordered] == [v2.id, v1.id]

    # A non-permutation is rejected.
    with pytest.raises(NovelInvalidOperationException):
        await volume_service.reorder_volumes(project.id, "user1", [v1.id])

    await volume_service.delete_volume(v1.id, "user1")
    with pytest.raises(NovelVolumeNotFoundException):
        await volume_service.get_volume(v1.id, "user1")


# --------------------------------------------------------------------------- #
# Chapter service
# --------------------------------------------------------------------------- #


async def test_chapter_lifecycle_and_scope(project_service, volume_service, chapter_service):
    project = await _make_project(project_service)
    volume = await volume_service.create_volume(project.id, "user1", title="Vol 1")

    c1 = await chapter_service.create_chapter(project.id, "user1", title="C1", volume_id=volume.id)
    c2 = await chapter_service.create_chapter(project.id, "user1", title="C2")
    assert c1.chapter_number == 1
    assert c2.chapter_number == 2

    with pytest.raises(NovelChapterNumberConflictException):
        await chapter_service.create_chapter(project.id, "user1", title="Dup", chapter_number=1)

    items, total = await chapter_service.list_chapters(project.id, "user1")
    assert total == 2
    scoped, scoped_total = await chapter_service.list_chapters(project.id, "user1", volume_id=volume.id)
    assert scoped_total == 1
    assert scoped[0].id == c1.id

    # A non-owner cannot read a chapter.
    with pytest.raises(NovelChapterNotFoundException):
        await chapter_service.get_chapter(c1.id, "user2")

    updated = await chapter_service.update_chapter(c1.id, "user1", title="Renamed", summary="summary")
    assert updated.title == "Renamed"
    assert updated.summary == "summary"


async def test_chapter_volume_must_belong_to_same_project(project_service, volume_service, chapter_service):
    project = await _make_project(project_service, title="P1")
    other = await _make_project(project_service, title="P2")
    foreign_volume = await volume_service.create_volume(other.id, "user1", title="V")

    with pytest.raises(NovelVolumeNotFoundException):
        await chapter_service.create_chapter(project.id, "user1", title="Bad", volume_id=foreign_volume.id)


async def test_chapter_number_conflict_on_update(project_service, chapter_service):
    project = await _make_project(project_service)
    c1 = await chapter_service.create_chapter(project.id, "user1", title="C1")
    await chapter_service.create_chapter(project.id, "user1", title="C2")

    with pytest.raises(NovelChapterNumberConflictException):
        await chapter_service.update_chapter(c1.id, "user1", chapter_number=2)


async def test_chapter_reorder_and_soft_delete(project_service, chapter_service):
    project = await _make_project(project_service)
    c1 = await chapter_service.create_chapter(project.id, "user1", title="C1")
    c2 = await chapter_service.create_chapter(project.id, "user1", title="C2")

    count = await chapter_service.reorder_chapters(project.id, "user1", [c2.id, c1.id])
    assert count == 2

    with pytest.raises(NovelInvalidOperationException):
        await chapter_service.reorder_chapters(project.id, "user1", [c1.id])

    await chapter_service.delete_chapter(c1.id, "user1")
    with pytest.raises(NovelChapterNotFoundException):
        await chapter_service.get_chapter(c1.id, "user1")

    # The freed number is reported as available. (Actually reusing it relies on
    # the PostgreSQL partial unique index, so it is covered by the integration
    # tests; SQLite ignores ``postgresql_where`` and would reject the insert.)
    assert await chapter_service.db_ops.novel_chapter_number_exists(project.id, 1) is False


# --------------------------------------------------------------------------- #
# Chapter revision service
# --------------------------------------------------------------------------- #


async def test_save_revision_creates_and_dedupes(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    rev1 = await revision_service.save_revision(chapter.id, "user1", "Chapter one body")
    assert rev1.revision_number == 1
    assert rev1.base_revision_id is None
    assert rev1.word_count == count_words("Chapter one body")
    assert rev1.source_type == RevisionSourceType.MANUAL

    # Unchanged content must NOT create a new version.
    same = await revision_service.save_revision(chapter.id, "user1", "Chapter one body")
    assert same.id == rev1.id
    _, total = await revision_service.list_revisions(chapter.id, "user1")
    assert total == 1

    rev2 = await revision_service.save_revision(
        chapter.id, "user1", "Chapter one body v2", base_revision_id=rev1.id, change_summary="edit"
    )
    assert rev2.revision_number == 2
    assert rev2.base_revision_id == rev1.id

    current = await revision_service.get_current_revision(chapter.id, "user1")
    assert current.id == rev2.id
    assert await revision_service.get_current_content(chapter.id, "user1") == "Chapter one body v2"

    revisions, total = await revision_service.list_revisions(chapter.id, "user1")
    assert total == 2
    assert [r.revision_number for r in revisions] == [2, 1]


async def test_save_revision_rejects_stale_base(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")
    await revision_service.save_revision(chapter.id, "user1", "v1")

    with pytest.raises(NovelConcurrentModificationException):
        await revision_service.save_revision(chapter.id, "user1", "v2", base_revision_id="cr-stale")


async def test_save_revision_ownership_and_missing_chapter(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    with pytest.raises(NovelChapterNotFoundException):
        await revision_service.save_revision(chapter.id, "user2", "hack")

    with pytest.raises(NovelChapterNotFoundException):
        await revision_service.save_revision("nc-missing", "user1", "body")


async def test_rollback_creates_new_revision(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    rev1 = await revision_service.save_revision(chapter.id, "user1", "first body")
    await revision_service.save_revision(chapter.id, "user1", "second body", base_revision_id=rev1.id)

    restored = await revision_service.rollback_to_revision(chapter.id, "user1", rev1.id)
    assert restored.revision_number == 3
    assert restored.source_type == RevisionSourceType.RESTORE
    assert restored.content_hash == rev1.content_hash

    assert await revision_service.get_current_content(chapter.id, "user1") == "first body"
    _, total = await revision_service.list_revisions(chapter.id, "user1")
    assert total == 3


async def test_rollback_missing_revision(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    with pytest.raises(NovelRevisionNotFoundException):
        await revision_service.rollback_to_revision(chapter.id, "user1", "cr-missing")


async def test_diff_and_revision_ownership(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")

    rev1 = await revision_service.save_revision(chapter.id, "user1", "line one\nline two")
    rev2 = await revision_service.save_revision(
        chapter.id, "user1", "line one\nline two changed", base_revision_id=rev1.id
    )

    diff = await revision_service.diff_revisions(rev1.id, rev2.id, "user1")
    assert diff["changed"] is True
    assert "line two changed" in diff["unified_diff"]

    with pytest.raises(NovelChapterNotFoundException):
        await revision_service.get_revision(rev1.id, "user2")

    with pytest.raises(NovelRevisionNotFoundException):
        await revision_service.get_revision("cr-missing", "user1")


async def test_soft_deleted_chapter_keeps_revisions(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await chapter_service.create_chapter(project.id, "user1", title="C1")
    rev1 = await revision_service.save_revision(chapter.id, "user1", "body")

    await chapter_service.delete_chapter(chapter.id, "user1")

    # The chapter is gone from the service view ...
    with pytest.raises(NovelChapterNotFoundException):
        await revision_service.list_revisions(chapter.id, "user1")

    # ... but the immutable history is retained.
    stored = await revision_service.db_ops.get_chapter_revision(rev1.id)
    assert stored is not None
    assert stored.id == rev1.id


# --------------------------------------------------------------------------- #
# Import service
# --------------------------------------------------------------------------- #


async def test_import_job_lifecycle(project_service, import_service):
    project = await _make_project(project_service)

    job = await import_service.create_import_job(project.id, "user1", source_filename="book.txt", source_format="txt")
    assert job.id.startswith("nij")
    assert job.status == ImportJobStatus.PENDING
    assert job.progress == 0

    with pytest.raises(ValidationException):
        await import_service.create_import_job(project.id, "user1", source_filename="", source_format="txt")

    with pytest.raises(NovelProjectNotFoundException):
        await import_service.create_import_job(project.id, "user2", source_filename="x", source_format="txt")

    running = await import_service.update_import_progress(job.id, "user1", progress=50, status=ImportJobStatus.RUNNING)
    assert running.progress == 50
    assert running.started_at is not None

    with pytest.raises(ValidationException):
        await import_service.update_import_progress(job.id, "user1", progress=150)

    done = await import_service.complete_import_job(job.id, "user1", {"chapters": 3})
    assert done.status == ImportJobStatus.COMPLETED
    assert done.progress == 100
    assert done.completed_at is not None

    result = await import_service.get_import_result(job.id, "user1")
    assert result["status"] == ImportJobStatus.COMPLETED
    assert result["result_summary"] == {"chapters": 3}

    with pytest.raises(NovelImportJobNotFoundException):
        await import_service.get_import_result(job.id, "user2")


async def test_import_job_failure_and_list(project_service, import_service):
    project = await _make_project(project_service)
    job = await import_service.create_import_job(project.id, "user1", source_filename="book.txt", source_format="txt")

    failed = await import_service.save_import_error(job.id, "user1", "parse error")
    assert failed.status == ImportJobStatus.FAILED
    assert failed.error_message == "parse error"
    assert failed.completed_at is not None

    items, total = await import_service.list_import_jobs(project.id, "user1")
    assert total == 1
    assert items[0].id == job.id

    with pytest.raises(ValidationException):
        await import_service.save_import_error(job.id, "user1", "")
