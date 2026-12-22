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

"""API tests for the read-only novel chapter list endpoint (M2.5.15).

The router is mounted on a minimal FastAPI application (the production
``aperag.app`` cannot be imported in the unit-test environment because the
LiteLLM disk cache is unavailable). Authentication is overridden with the
project's own ``required_user`` dependency, and the chapter service is bound to
the shared in-memory ``novel_session``; the router, service, repository and
models are the real implementations.
"""

import httpx
import pytest
from fastapi import FastAPI

from aperag.db.models import Role, User
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.models import NovelChapterStatus
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_volume_service import NovelVolumeService
from aperag.views.auth import required_user
from aperag.views.novel import get_novel_chapter_service
from aperag.views.novel import router as novel_router

USER = "user1"
OTHER_USER = "user2"
PROJECTS_PATH = "/api/v1/novel/projects"


def _chapters_path(project_id: str) -> str:
    return f"{PROJECTS_PATH}/{project_id}/chapters"


# --------------------------------------------------------------------------- #
# App / client fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def app(novel_session):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[get_novel_chapter_service] = lambda: NovelChapterService(session=novel_session)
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


@pytest.fixture
def volume_service(novel_session):
    return NovelVolumeService(session=novel_session)


@pytest.fixture
def chapter_service(novel_session):
    return NovelChapterService(session=novel_session)


async def _make_project(project_service, user_id=USER, title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_chapter(chapter_service, project_id, user_id=USER, title="Chapter", **kwargs):
    return await chapter_service.create_chapter(project_id, user_id, title=title, **kwargs)


# --------------------------------------------------------------------------- #
# List chapters
# --------------------------------------------------------------------------- #
async def test_list_chapters_returns_owner_chapters(client, app, project_service, volume_service, chapter_service):
    project = await _make_project(project_service, title="Alpha")
    volume = await volume_service.create_volume(project.id, USER, title="Vol 1")
    first = await _make_chapter(chapter_service, project.id, title="Chapter 1", summary="Opening")
    second = await _make_chapter(chapter_service, project.id, title="Chapter 2", volume_id=volume.id)
    _login(app)

    response = await client.get(_chapters_path(project.id))

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["total_pages"] == 1
    assert body["has_next"] is False
    assert body["has_prev"] is False
    assert [item["id"] for item in body["items"]] == [first.id, second.id]

    item = body["items"][0]
    assert item["project_id"] == project.id
    assert item["volume_id"] is None
    assert item["chapter_number"] == 1
    assert item["title"] == "Chapter 1"
    assert item["summary"] == "Opening"
    assert item["status"] == "DRAFT"
    assert item["current_revision_id"] is None
    assert item["word_count"] == 0
    assert item["sort_order"] == 1
    assert item["gmt_created"]
    assert item["gmt_updated"]

    assert body["items"][1]["volume_id"] == volume.id

    # Internal bookkeeping fields are never exposed.
    for hidden in ("gmt_deleted", "document_id", "document_sync_status", "document_synced_revision_id"):
        assert hidden not in item


async def test_list_chapters_requires_authentication(client, project_service, chapter_service):
    project = await _make_project(project_service)
    await _make_chapter(chapter_service, project.id)

    response = await client.get(_chapters_path(project.id))

    assert response.status_code == 401


async def test_list_chapters_rejects_non_owner(client, app, project_service, chapter_service):
    foreign = await _make_project(project_service, user_id=OTHER_USER)
    await _make_chapter(chapter_service, foreign.id, user_id=OTHER_USER)
    _login(app)

    response = await client.get(_chapters_path(foreign.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_list_chapters_missing_project_returns_404(client, app):
    _login(app)

    response = await client.get(_chapters_path("npmissing"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_list_chapters_soft_deleted_project_returns_404(client, app, project_service, chapter_service):
    project = await _make_project(project_service)
    await _make_chapter(chapter_service, project.id)
    await project_service.delete_project(project.id, USER)
    _login(app)

    response = await client.get(_chapters_path(project.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_list_chapters_pagination(client, app, project_service, chapter_service):
    project = await _make_project(project_service)
    for title in ("C1", "C2", "C3"):
        await _make_chapter(chapter_service, project.id, title=title)
    _login(app)

    first = await client.get(_chapters_path(project.id), params={"page": 1, "page_size": 2})
    assert first.status_code == 200
    first_body = first.json()
    assert [item["title"] for item in first_body["items"]] == ["C1", "C2"]
    assert first_body["total"] == 3
    assert first_body["page"] == 1
    assert first_body["page_size"] == 2
    assert first_body["total_pages"] == 2
    assert first_body["has_next"] is True
    assert first_body["has_prev"] is False

    second = await client.get(_chapters_path(project.id), params={"page": 2, "page_size": 2})
    assert second.status_code == 200
    second_body = second.json()
    assert [item["title"] for item in second_body["items"]] == ["C3"]
    assert second_body["total"] == 3
    assert second_body["page"] == 2
    assert second_body["total_pages"] == 2
    assert second_body["has_next"] is False
    assert second_body["has_prev"] is True


@pytest.mark.parametrize("params", [{"page": 0}, {"page_size": 0}, {"page_size": 101}])
async def test_list_chapters_rejects_invalid_pagination(client, app, project_service, chapter_service, params):
    project = await _make_project(project_service)
    await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.get(_chapters_path(project.id), params=params)

    assert response.status_code == 400
    assert response.json()["error_code"] == "INVALID_PARAMETER"


@pytest.mark.parametrize("params", [{"page": "abc"}, {"page_size": "abc"}])
async def test_list_chapters_rejects_non_integer_pagination(client, app, project_service, chapter_service, params):
    project = await _make_project(project_service)
    await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.get(_chapters_path(project.id), params=params)

    assert response.status_code == 422


async def test_list_chapters_filters_by_volume(client, app, project_service, volume_service, chapter_service):
    project = await _make_project(project_service)
    volume = await volume_service.create_volume(project.id, USER, title="Vol 1")
    in_volume = await _make_chapter(chapter_service, project.id, title="Inside", volume_id=volume.id)
    await _make_chapter(chapter_service, project.id, title="Outside")
    _login(app)

    response = await client.get(_chapters_path(project.id), params={"volume_id": volume.id})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [in_volume.id]


async def test_list_chapters_filters_by_status(client, app, project_service, chapter_service):
    project = await _make_project(project_service)
    draft = await _make_chapter(chapter_service, project.id, title="Draft")
    active = await _make_chapter(chapter_service, project.id, title="Active")
    await chapter_service.update_chapter(active.id, USER, status=NovelChapterStatus.ACTIVE)
    _login(app)

    active_response = await client.get(_chapters_path(project.id), params={"status": "ACTIVE"})
    assert active_response.status_code == 200
    assert active_response.json()["total"] == 1
    assert [item["id"] for item in active_response.json()["items"]] == [active.id]
    assert active_response.json()["items"][0]["status"] == "ACTIVE"

    draft_response = await client.get(_chapters_path(project.id), params={"status": "DRAFT"})
    assert draft_response.json()["total"] == 1
    assert [item["id"] for item in draft_response.json()["items"]] == [draft.id]

    archived_response = await client.get(_chapters_path(project.id), params={"status": "ARCHIVED"})
    assert archived_response.json()["total"] == 0
    assert archived_response.json()["items"] == []


async def test_list_chapters_rejects_invalid_status(client, app, project_service):
    project = await _make_project(project_service)
    _login(app)

    response = await client.get(_chapters_path(project.id), params={"status": "UNKNOWN"})

    assert response.status_code == 400
    body = response.json()
    assert body["error_code"] == "INVALID_PARAMETER"
    assert "status" in body["message"]


async def test_list_chapters_empty_project_structure(client, app, project_service):
    project = await _make_project(project_service)
    _login(app)

    response = await client.get(_chapters_path(project.id))

    assert response.status_code == 200
    assert response.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
        "total_pages": 1,
        "has_next": False,
        "has_prev": False,
    }


async def test_list_chapters_is_scoped_to_the_requested_project(client, app, project_service, chapter_service):
    project = await _make_project(project_service, title="Alpha")
    other = await _make_project(project_service, title="Beta")
    own = await _make_chapter(chapter_service, project.id, title="Own")
    await _make_chapter(chapter_service, other.id, title="Other")
    _login(app)

    response = await client.get(_chapters_path(project.id))

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [own.id]


async def test_list_chapters_ignores_client_supplied_user_id(client, app, project_service, chapter_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.get(_chapters_path(project.id), params={"user_id": OTHER_USER})

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [chapter.id]
