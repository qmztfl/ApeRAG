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

"""Unit tests for the novel repositories (in-memory SQLite)."""

import pytest

from aperag.db.ops import AsyncDatabaseOps
from aperag.novel.models import (
    ChapterRevision,
    NovelChapter,
    NovelImportJob,
    NovelProject,
    NovelVolume,
    RevisionSourceType,
)
from aperag.novel.repositories import (
    REVISION_WRITE_CONFLICT,
    REVISION_WRITE_CREATED,
    REVISION_WRITE_NOT_FOUND,
    REVISION_WRITE_UNCHANGED,
)


@pytest.fixture
def repo(novel_session):
    return AsyncDatabaseOps(novel_session)


async def _make_project(repo, user_id="user1", title="Project"):
    return await repo.create_novel_project(NovelProject(user_id=user_id, title=title))


async def test_project_crud_and_ownership(repo):
    project = await _make_project(repo)
    assert project.id.startswith("np")

    assert (await repo.get_novel_project_by_id(project.id, "user1")).title == "Project"
    # A different user must not see the project.
    assert await repo.get_novel_project_by_id(project.id, "user2") is None

    items, total = await repo.list_novel_projects_by_user("user1")
    assert total == 1 and items[0].id == project.id
    assert (await repo.list_novel_projects_by_user("user2"))[1] == 0

    updated = await repo.update_novel_project(project.id, "user1", {"title": "Renamed", "genre": "fantasy"})
    assert updated.title == "Renamed"
    assert updated.genre == "fantasy"

    assert await repo.soft_delete_novel_project(project.id, "user1") is True
    assert await repo.get_novel_project_by_id(project.id, "user1") is None
    # Already deleted -> False.
    assert await repo.soft_delete_novel_project(project.id, "user1") is False


async def test_volume_helpers(repo):
    project = await _make_project(repo)
    volume = await repo.create_novel_volume(
        NovelVolume(project_id=project.id, title="Volume 1", volume_number=1, sort_order=1)
    )
    assert volume.id.startswith("nv")

    assert await repo.max_novel_volume_number(project.id) == 1
    assert await repo.max_novel_volume_sort_order(project.id) == 1
    assert await repo.novel_volume_number_exists(project.id, 1) is True
    assert await repo.novel_volume_number_exists(project.id, 2) is False
    assert len(await repo.list_novel_volumes_by_project(project.id)) == 1

    # Deleting a volume detaches its chapters.
    chapter = await repo.create_novel_chapter(
        NovelChapter(project_id=project.id, volume_id=volume.id, chapter_number=1, title="C1")
    )
    assert await repo.delete_novel_volume(volume.id, project.id) is True
    detached = await repo.get_novel_chapter(chapter.id)
    assert detached.volume_id is None


async def test_chapter_helpers_and_soft_delete(repo):
    project = await _make_project(repo)
    chapter = await repo.create_novel_chapter(NovelChapter(project_id=project.id, chapter_number=1, title="C1"))
    assert chapter.id.startswith("nc")

    assert await repo.novel_chapter_number_exists(project.id, 1) is True
    assert await repo.novel_chapter_number_exists(project.id, 2) is False
    assert await repo.max_novel_chapter_number(project.id) == 1
    assert await repo.count_novel_chapters(project.id) == 1

    items, total = await repo.list_novel_chapters_by_project(project.id)
    assert total == 1 and items[0].id == chapter.id

    assert await repo.soft_delete_novel_chapter(chapter.id, project.id) is True
    assert await repo.get_novel_chapter(chapter.id) is None
    assert await repo.novel_chapter_number_exists(project.id, 1) is False


async def test_revision_atomic_write_flow(repo):
    project = await _make_project(repo)
    chapter = await repo.create_novel_chapter(NovelChapter(project_id=project.id, chapter_number=1, title="C1"))

    def factory(number, content_hash):
        return ChapterRevision(
            revision_number=number,
            content_hash=content_hash,
            content_path=f"novel/{project.id}/{chapter.id}/{content_hash}.md",
            content_format="markdown",
            word_count=10,
            source_type=RevisionSourceType.MANUAL,
            created_by="user1",
        )

    created = await repo.create_chapter_revision_atomic(
        chapter.id, project.id, lambda n: factory(n, "hash1"), "hash1", None
    )
    assert created.status == REVISION_WRITE_CREATED
    assert created.revision.revision_number == 1

    refreshed = await repo.get_novel_chapter(chapter.id)
    assert refreshed.current_revision_id == created.revision.id

    # Same content hash -> no new revision.
    unchanged = await repo.create_chapter_revision_atomic(
        chapter.id, project.id, lambda n: factory(n, "hash1"), "hash1", created.revision.id
    )
    assert unchanged.status == REVISION_WRITE_UNCHANGED
    assert unchanged.revision.id == created.revision.id

    # Stale base -> conflict, no write.
    conflict = await repo.create_chapter_revision_atomic(
        chapter.id, project.id, lambda n: factory(n, "hash2"), "hash2", "cr-stale"
    )
    assert conflict.status == REVISION_WRITE_CONFLICT

    # Valid next revision.
    second = await repo.create_chapter_revision_atomic(
        chapter.id, project.id, lambda n: factory(n, "hash2"), "hash2", created.revision.id
    )
    assert second.status == REVISION_WRITE_CREATED
    assert second.revision.revision_number == 2
    assert second.revision.base_revision_id == created.revision.id

    assert await repo.count_chapter_revisions(chapter.id) == 2
    revisions, total = await repo.list_chapter_revisions_by_chapter(chapter.id)
    assert total == 2
    # Ordered by revision_number desc.
    assert [r.revision_number for r in revisions] == [2, 1]


async def test_revision_atomic_write_chapter_not_found(repo):
    result = await repo.create_chapter_revision_atomic("nc-missing", "np-missing", lambda n: None, "hash", None)
    assert result.status == REVISION_WRITE_NOT_FOUND


async def test_import_job_crud(repo):
    project = await _make_project(repo)
    job = await repo.create_novel_import_job(
        NovelImportJob(project_id=project.id, source_filename="book.txt", source_format="txt")
    )
    assert job.id.startswith("nij")

    assert (await repo.get_novel_import_job(job.id)).id == job.id
    assert await repo.get_novel_import_job(job.id, "np-other") is None

    items, total = await repo.list_novel_import_jobs_by_project(project.id)
    assert total == 1 and items[0].id == job.id

    updated = await repo.update_novel_import_job(job.id, {"progress": 50})
    assert updated.progress == 50
