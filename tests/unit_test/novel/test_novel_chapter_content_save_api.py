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

"""API tests for saving novel chapter bodies (M2.5.23).

Every save must go through ``ChapterRevisionService.save_revision`` and create
an immutable revision; the optimistic concurrency baseline is mandatory and
``null`` means "the chapter must still have no revision".
"""

from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from aperag.db.models import Role, User
from aperag.exception_handlers import register_exception_handlers
from aperag.exceptions import NovelConcurrentModificationException
from aperag.novel.content_store import NovelContentStore
from aperag.novel.diff import sha256_hex
from aperag.novel.knowledge_models import InvalidationJobStatus, NovelKnowledgeInvalidationJob
from aperag.novel.models import ChapterRevision
from aperag.objectstore.local import AsyncLocal, LocalConfig
from aperag.service.chapter_document_sync_service import ChapterDocumentSyncService
from aperag.service.chapter_revision_service import ChapterRevisionService
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_project_service import NovelProjectService
from aperag.views.auth import required_user
from aperag.views.novel import get_chapter_revision_service, get_novel_chapter_service
from aperag.views.novel import router as novel_router

USER = "user1"
OTHER_USER = "user2"
PROJECTS_PATH = "/api/v1/novel/projects"


def _chapters_path(project_id: str) -> str:
    return f"{PROJECTS_PATH}/{project_id}/chapters"


def _content_path(project_id: str, chapter_id: str) -> str:
    return f"{_chapters_path(project_id)}/{chapter_id}/content"


def _payload(content: str, base_revision_id=None, **extra) -> dict:
    body = {"content": content, "base_revision_id": base_revision_id}
    body.update(extra)
    return body


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def content_store(tmp_path):
    return NovelContentStore(store=AsyncLocal(LocalConfig(root_dir=str(tmp_path))))


@pytest.fixture
def revision_service(novel_session, content_store):
    sync_service = ChapterDocumentSyncService(session=novel_session, content_store=content_store)
    return ChapterRevisionService(
        session=novel_session,
        content_store=content_store,
        document_sync_service=sync_service,
    )


@pytest.fixture
def chapter_service(novel_session):
    return NovelChapterService(session=novel_session)


@pytest.fixture
def app(novel_session, revision_service, chapter_service):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[get_novel_chapter_service] = lambda: chapter_service
    application.dependency_overrides[get_chapter_revision_service] = lambda: revision_service
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


def _user(user_id: str) -> User:
    return User(
        id=user_id,
        username=user_id,
        email=f"{user_id}@example.com",
        hashed_password="not-a-real-hash",
        role=Role.RO,
        is_active=True,
    )


def _login(app: FastAPI, user_id: str = USER) -> None:
    app.dependency_overrides[required_user] = lambda: _user(user_id)


@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


async def _make_project(project_service, user_id=USER, title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_chapter(chapter_service, project_id, user_id=USER, title="Chapter"):
    return await chapter_service.create_chapter(project_id, user_id, title=title)


async def _revision_count(novel_session) -> int:
    return await novel_session.scalar(select(func.count(ChapterRevision.id)))


async def _invalidation_jobs(novel_session, chapter_id) -> list[NovelKnowledgeInvalidationJob]:
    result = await novel_session.execute(
        select(NovelKnowledgeInvalidationJob).where(NovelKnowledgeInvalidationJob.chapter_id == chapter_id)
    )
    return list(result.scalars().all())


# --------------------------------------------------------------------------- #
# Normal saves
# --------------------------------------------------------------------------- #
async def test_first_save_creates_the_initial_revision(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.post(_content_path(project.id, chapter.id), json=_payload("Hello world", None))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "chapter_id",
        "revision_id",
        "revision_number",
        "current_revision_id",
        "word_count",
        "content_hash",
        "created_by",
        "gmt_created",
        "document_sync_status",
        "document_sync_error",
    }
    assert body["chapter_id"] == chapter.id
    assert body["revision_number"] == 1
    assert body["current_revision_id"] == body["revision_id"]
    assert body["word_count"] == 2
    assert body["content_hash"] == sha256_hex("Hello world")
    assert body["created_by"] == USER
    assert body["gmt_created"]
    # The internal object-store path is never exposed.
    assert "content_path" not in body

    stored = await revision_service.get_current_revision(chapter.id, USER)
    assert stored is not None
    assert stored.id == body["revision_id"]

    # The read API and the detail API agree with the save response.
    content = await client.get(_content_path(project.id, chapter.id))
    assert content.status_code == 200
    assert content.json() == {
        "chapter_id": chapter.id,
        "current_revision_id": body["revision_id"],
        "content": "Hello world",
    }
    detail = await client.get(f"{_chapters_path(project.id)}/{chapter.id}")
    assert detail.json()["current_revision_id"] == body["revision_id"]
    assert detail.json()["word_count"] == 2


async def test_save_on_existing_revision_creates_the_next_one(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "First body")
    _login(app)

    response = await client.post(
        _content_path(project.id, chapter.id),
        json=_payload("Second body", first.id),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["revision_number"] == 2
    assert body["revision_id"] != first.id
    assert body["current_revision_id"] == body["revision_id"]

    content = await client.get(_content_path(project.id, chapter.id))
    assert content.json()["content"] == "Second body"
    assert content.json()["current_revision_id"] == body["revision_id"]


async def test_saving_identical_content_does_not_create_a_revision(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "Same body")
    _login(app)

    response = await client.post(
        _content_path(project.id, chapter.id),
        json=_payload("Same body", first.id),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["revision_id"] == first.id
    assert body["revision_number"] == 1
    assert await _revision_count(novel_session) == 1


async def test_revision_numbers_increase_and_history_stays_readable(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "v1")
    second = await revision_service.save_revision(chapter.id, USER, "v2", base_revision_id=first.id)
    _login(app)

    third = await client.post(
        _content_path(project.id, chapter.id),
        json=_payload("v3", second.id),
    )

    assert third.status_code == 200
    assert [first.revision_number, second.revision_number, third.json()["revision_number"]] == [1, 2, 3]
    # Immutable history: older revisions keep their own body.
    assert await revision_service.get_revision_content(first.id, USER) == "v1"
    assert await revision_service.get_revision_content(second.id, USER) == "v2"


async def test_chapters_allocate_revision_numbers_independently(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter_one = await _make_chapter(chapter_service, project.id, title="One")
    chapter_two = await _make_chapter(chapter_service, project.id, title="Two")
    await revision_service.save_revision(chapter_one.id, USER, "one-v1")
    _login(app)

    response = await client.post(
        _content_path(project.id, chapter_two.id),
        json=_payload("two-v1", None),
    )

    assert response.status_code == 200
    assert response.json()["revision_number"] == 1


# --------------------------------------------------------------------------- #
# Authentication / ownership
# --------------------------------------------------------------------------- #
async def test_save_requires_authentication(client, project_service, chapter_service, novel_session):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)

    response = await client.post(_content_path(project.id, chapter.id), json=_payload("Body", None))

    assert response.status_code == 401
    assert await _revision_count(novel_session) == 0


async def test_save_rejects_non_owner(client, app, project_service, chapter_service, novel_session):
    foreign = await _make_project(project_service, user_id=OTHER_USER, title="Foreign")
    chapter = await _make_chapter(chapter_service, foreign.id, user_id=OTHER_USER)
    _login(app)

    response = await client.post(_content_path(foreign.id, chapter.id), json=_payload("Hijack", None))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"
    assert await _revision_count(novel_session) == 0


async def test_save_missing_project_returns_404(client, app):
    _login(app)

    response = await client.post(_content_path("npmissing", "nc-missing"), json=_payload("Body", None))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_save_missing_chapter_returns_404(client, app, project_service):
    project = await _make_project(project_service)
    _login(app)

    response = await client.post(_content_path(project.id, "ncmissing"), json=_payload("Body", None))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"


async def test_save_rejects_chapter_from_another_project(client, app, project_service, chapter_service, novel_session):
    project = await _make_project(project_service, title="Alpha")
    other = await _make_project(project_service, title="Beta")
    foreign_chapter = await _make_chapter(chapter_service, other.id, title="Elsewhere")
    _login(app)

    response = await client.post(_content_path(project.id, foreign_chapter.id), json=_payload("Body", None))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"
    assert await _revision_count(novel_session) == 0


@pytest.mark.parametrize(
    "extra",
    [
        {"user_id": OTHER_USER},
        {"created_by": OTHER_USER},
        {"content_path": "/tmp/forged.md"},
        {"revision_number": 99},
        {"source_type": "IMPORT"},
        {"chapter_id": "nc-forged"},
    ],
)
async def test_save_rejects_server_owned_fields(client, app, project_service, chapter_service, extra):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.post(
        _content_path(project.id, chapter.id),
        json=_payload("Body", None, **extra),
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "payload",
    [
        {"content": "Body"},
        {"base_revision_id": None},
        {"content": "Body", "base_revision_id": None, "change_summary": 5},
    ],
)
async def test_save_validates_the_payload(client, app, project_service, chapter_service, payload):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.post(_content_path(project.id, chapter.id), json=payload)

    assert response.status_code == 422


# --------------------------------------------------------------------------- #
# Optimistic concurrency
# --------------------------------------------------------------------------- #
async def test_stale_baseline_is_rejected_and_pointer_is_unchanged(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "v1")
    current = await revision_service.save_revision(chapter.id, USER, "v2", base_revision_id=first.id)
    _login(app)

    response = await client.post(_content_path(project.id, chapter.id), json=_payload("stale write", first.id))

    assert response.status_code == 409
    assert response.json()["error_code"] == "NOVEL_CONCURRENT_MODIFICATION"

    detail = await client.get(f"{_chapters_path(project.id)}/{chapter.id}")
    assert detail.json()["current_revision_id"] == current.id
    content = await client.get(_content_path(project.id, chapter.id))
    assert content.json()["content"] == "v2"


async def test_null_baseline_conflicts_when_a_revision_already_exists(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    existing = await revision_service.save_revision(chapter.id, USER, "v1")
    _login(app)

    response = await client.post(_content_path(project.id, chapter.id), json=_payload("first body", None))

    assert response.status_code == 409
    assert response.json()["error_code"] == "NOVEL_CONCURRENT_MODIFICATION"

    detail = await client.get(f"{_chapters_path(project.id)}/{chapter.id}")
    assert detail.json()["current_revision_id"] == existing.id


async def test_racing_writers_with_the_same_baseline_do_not_overwrite(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    base = await revision_service.save_revision(chapter.id, USER, "v1")
    _login(app)

    winner = await client.post(_content_path(project.id, chapter.id), json=_payload("winner", base.id))
    loser = await client.post(_content_path(project.id, chapter.id), json=_payload("loser", base.id))

    assert winner.status_code == 200
    assert loser.status_code == 409

    content = await client.get(_content_path(project.id, chapter.id))
    assert content.json()["content"] == "winner"
    assert content.json()["current_revision_id"] == winner.json()["revision_id"]


async def test_omitted_baseline_keeps_legacy_service_behaviour(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "v1")

    second = await revision_service.save_revision(chapter.id, USER, "v2")

    assert second.id != first.id
    assert second.revision_number == 2


async def test_explicit_null_baseline_is_enforced_in_the_service(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    await revision_service.save_revision(chapter.id, USER, "v1")

    with pytest.raises(NovelConcurrentModificationException):
        await revision_service.save_revision(chapter.id, USER, "v2", base_revision_id=None)


# --------------------------------------------------------------------------- #
# Data integrity / document sync
# --------------------------------------------------------------------------- #
async def test_save_routes_through_the_document_sync_service(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)
    sync_mock = AsyncMock(return_value=None)
    revision_service.document_sync_service.sync_chapter_document = sync_mock

    response = await client.post(_content_path(project.id, chapter.id), json=_payload("Body", None))

    assert response.status_code == 200
    sync_mock.assert_awaited_once()
    assert sync_mock.await_args.kwargs["revision"].id == response.json()["revision_id"]
    assert sync_mock.await_args.kwargs["raise_on_failure"] is False


async def test_save_does_not_leak_storage_paths(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.post(_content_path(project.id, chapter.id), json=_payload("Body", None))

    revision = await revision_service.get_current_revision(chapter.id, USER)
    assert revision is not None
    assert revision.content_path not in response.text
    assert "content_path" not in response.json()


# --------------------------------------------------------------------------- #
# Knowledge invalidation job enqueue (M2.7.5a)
# --------------------------------------------------------------------------- #
async def test_save_enqueues_one_job_per_revision_and_skips_unchanged_bodies(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    first = await client.post(_content_path(project.id, chapter.id), json=_payload("第一版正文", None))
    assert first.status_code == 200
    first_revision_id = first.json()["revision_id"]

    jobs = await _invalidation_jobs(novel_session, chapter.id)
    assert len(jobs) == 1
    assert jobs[0].target_revision_id == first_revision_id
    assert jobs[0].base_revision_id is None
    assert jobs[0].project_id == project.id
    assert jobs[0].status == InvalidationJobStatus.PENDING

    second = await client.post(_content_path(project.id, chapter.id), json=_payload("第二版正文", first_revision_id))
    assert second.status_code == 200
    second_revision_id = second.json()["revision_id"]
    jobs = await _invalidation_jobs(novel_session, chapter.id)
    assert len(jobs) == 2
    assert {job.target_revision_id for job in jobs} == {first_revision_id, second_revision_id}
    newest = next(job for job in jobs if job.target_revision_id == second_revision_id)
    assert newest.base_revision_id == first_revision_id

    # Re-saving the current body creates neither a revision nor a job.
    unchanged = await client.post(
        _content_path(project.id, chapter.id), json=_payload("第二版正文", second_revision_id)
    )
    assert unchanged.status_code == 200
    assert unchanged.json()["revision_id"] == second_revision_id
    assert await _revision_count(novel_session) == 2
    assert len(await _invalidation_jobs(novel_session, chapter.id)) == 2


async def test_rollback_enqueues_a_job_for_the_restore_revision(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    first = await revision_service.save_revision(chapter.id, USER, "第一版正文")
    second = await revision_service.save_revision(chapter.id, USER, "第二版正文", base_revision_id=first.id)

    restored = await revision_service.rollback_to_revision(chapter.id, USER, first.id)

    jobs = await _invalidation_jobs(novel_session, chapter.id)
    assert len(jobs) == 3
    restored_job = next(job for job in jobs if job.target_revision_id == restored.id)
    assert restored_job.base_revision_id == second.id
    assert restored_job.status == InvalidationJobStatus.PENDING


async def test_chapter_soft_delete_neither_creates_nor_cancels_invalidation_jobs(
    project_service, chapter_service, revision_service, novel_session
):
    """Soft delete keeps the revision history and the already enqueued job."""
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    await revision_service.save_revision(chapter.id, USER, "待删除章节正文")

    await chapter_service.delete_chapter(chapter.id, USER)

    jobs = await _invalidation_jobs(novel_session, chapter.id)
    assert len(jobs) == 1
    assert jobs[0].status == InvalidationJobStatus.PENDING
    assert await _revision_count(novel_session) == 1
