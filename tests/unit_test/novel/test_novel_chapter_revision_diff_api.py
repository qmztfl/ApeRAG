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

"""API tests for diffing two historical chapter revisions (M2.5.33)."""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from aperag.db.models import Role, User
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.content_store import NovelContentStore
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

EXPECTED_KEYS = {
    "old_label",
    "new_label",
    "unified_diff",
    "added_lines",
    "removed_lines",
    "changed",
    "hunks",
}


def _chapters_path(project_id: str) -> str:
    return f"{PROJECTS_PATH}/{project_id}/chapters"


def _diff_path(project_id: str, chapter_id: str) -> str:
    return f"{_chapters_path(project_id)}/{chapter_id}/revisions/diff"


def _diff_params(from_revision_id: str, to_revision_id: str) -> dict:
    return {"from_revision_id": from_revision_id, "to_revision_id": to_revision_id}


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
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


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


async def _make_project(project_service, user_id=USER, title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_chapter(chapter_service, project_id, user_id=USER, title="Chapter"):
    return await chapter_service.create_chapter(project_id, user_id, title=title)


async def _revision_count(novel_session) -> int:
    return await novel_session.scalar(select(func.count(ChapterRevision.id)))


async def test_diff_two_revisions_of_one_chapter(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "line one\nline two")
    second = await revision_service.save_revision(
        chapter.id, USER, "line one\nline two changed", base_revision_id=first.id
    )
    _login(app)

    response = await client.get(
        _diff_path(project.id, chapter.id),
        params=_diff_params(first.id, second.id),
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == EXPECTED_KEYS
    assert body["old_label"] == "revision:1"
    assert body["new_label"] == "revision:2"
    assert body["changed"] is True
    assert "line two changed" in body["unified_diff"]


async def test_diff_query_parameters_select_direction(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "alpha")
    second = await revision_service.save_revision(chapter.id, USER, "beta", base_revision_id=first.id)
    _login(app)

    forward = await client.get(_diff_path(project.id, chapter.id), params=_diff_params(first.id, second.id))
    backward = await client.get(_diff_path(project.id, chapter.id), params=_diff_params(second.id, first.id))

    assert forward.status_code == 200
    assert backward.status_code == 200
    assert forward.json()["old_label"] == "revision:1"
    assert forward.json()["new_label"] == "revision:2"
    assert backward.json()["old_label"] == "revision:2"
    assert backward.json()["new_label"] == "revision:1"


async def test_diff_reports_added_and_removed_lines(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "keep\nremove me")
    second = await revision_service.save_revision(chapter.id, USER, "keep\nadd me", base_revision_id=first.id)
    _login(app)

    response = await client.get(_diff_path(project.id, chapter.id), params=_diff_params(first.id, second.id))

    assert response.status_code == 200
    body = response.json()
    assert body["removed_lines"] == 1
    assert body["added_lines"] == 1
    assert "-remove me" in body["unified_diff"]
    assert "+add me" in body["unified_diff"]
    assert body["hunks"]


async def test_diff_identical_bodies_is_unchanged(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    # A revision is only created when the body differs from the current one, so
    # identical content is produced by returning to an earlier body.
    first = await revision_service.save_revision(chapter.id, USER, "same body")
    middle = await revision_service.save_revision(chapter.id, USER, "other body", base_revision_id=first.id)
    third = await revision_service.save_revision(chapter.id, USER, "same body", base_revision_id=middle.id)
    _login(app)

    response = await client.get(_diff_path(project.id, chapter.id), params=_diff_params(first.id, third.id))

    assert response.status_code == 200
    body = response.json()
    assert body["changed"] is False
    assert body["unified_diff"] == ""
    assert body["added_lines"] == 0
    assert body["removed_lines"] == 0
    assert body["hunks"] == []


async def test_diff_empty_body(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    empty = await revision_service.save_revision(chapter.id, USER, "")
    filled = await revision_service.save_revision(chapter.id, USER, "now it has text", base_revision_id=empty.id)
    _login(app)

    response = await client.get(_diff_path(project.id, chapter.id), params=_diff_params(empty.id, filled.id))

    assert response.status_code == 200
    body = response.json()
    assert body["changed"] is True
    assert body["removed_lines"] == 0
    assert body["added_lines"] == 1
    assert "+now it has text" in body["unified_diff"]


async def test_diff_missing_from_revision_returns_404(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    revision = await revision_service.save_revision(chapter.id, USER, "body")
    _login(app)

    response = await client.get(_diff_path(project.id, chapter.id), params=_diff_params("cr-missing", revision.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"


async def test_diff_missing_to_revision_returns_404(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    revision = await revision_service.save_revision(chapter.id, USER, "body")
    _login(app)

    response = await client.get(_diff_path(project.id, chapter.id), params=_diff_params(revision.id, "cr-missing"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"


async def test_diff_from_revision_in_another_chapter_returns_404(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter_one = await _make_chapter(chapter_service, project.id, title="One")
    chapter_two = await _make_chapter(chapter_service, project.id, title="Two")
    local = await revision_service.save_revision(chapter_one.id, USER, "local body")
    foreign = await revision_service.save_revision(chapter_two.id, USER, "other secret")
    _login(app)

    response = await client.get(_diff_path(project.id, chapter_one.id), params=_diff_params(foreign.id, local.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"
    assert "other secret" not in response.text


async def test_diff_to_revision_in_another_chapter_returns_404(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter_one = await _make_chapter(chapter_service, project.id, title="One")
    chapter_two = await _make_chapter(chapter_service, project.id, title="Two")
    local = await revision_service.save_revision(chapter_one.id, USER, "local body")
    foreign = await revision_service.save_revision(chapter_two.id, USER, "other secret")
    _login(app)

    response = await client.get(_diff_path(project.id, chapter_one.id), params=_diff_params(local.id, foreign.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"
    assert "other secret" not in response.text


async def test_diff_denies_non_owner(client, app, project_service, chapter_service, revision_service):
    foreign = await _make_project(project_service, user_id=OTHER_USER, title="Foreign")
    chapter = await _make_chapter(chapter_service, foreign.id, user_id=OTHER_USER)
    first = await revision_service.save_revision(chapter.id, OTHER_USER, "secret one")
    second = await revision_service.save_revision(chapter.id, OTHER_USER, "secret two", base_revision_id=first.id)
    _login(app)

    response = await client.get(_diff_path(foreign.id, chapter.id), params=_diff_params(first.id, second.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"
    assert "secret" not in response.text


async def test_diff_missing_chapter_returns_404(client, app, project_service):
    project = await _make_project(project_service)
    _login(app)

    response = await client.get(_diff_path(project.id, "nc-missing"), params=_diff_params("cr-1", "cr-2"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"


async def test_diff_requires_both_revision_parameters(client, app, project_service, chapter_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    missing_from = await client.get(_diff_path(project.id, chapter.id), params={"to_revision_id": "cr-2"})
    missing_to = await client.get(_diff_path(project.id, chapter.id), params={"from_revision_id": "cr-1"})

    assert missing_from.status_code == 422
    assert missing_to.status_code == 422


async def test_diff_does_not_expose_storage_internals(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "first body")
    second = await revision_service.save_revision(chapter.id, USER, "second body", base_revision_id=first.id)
    _login(app)

    response = await client.get(_diff_path(project.id, chapter.id), params=_diff_params(first.id, second.id))

    assert response.status_code == 200
    body = response.json()
    assert "content_path" not in body
    assert first.content_path not in response.text
    assert second.content_path not in response.text


async def test_diff_is_read_only(client, app, project_service, chapter_service, revision_service, novel_session):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "first body")
    current = await revision_service.save_revision(chapter.id, USER, "second body", base_revision_id=first.id)
    revisions_before = await _revision_count(novel_session)
    _login(app)

    response = await client.get(_diff_path(project.id, chapter.id), params=_diff_params(first.id, current.id))
    detail = await client.get(f"{_chapters_path(project.id)}/{chapter.id}")

    assert response.status_code == 200
    assert await _revision_count(novel_session) == revisions_before
    assert detail.json()["current_revision_id"] == current.id
    assert current.revision_number == 2
