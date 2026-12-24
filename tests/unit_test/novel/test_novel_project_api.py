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

"""API tests for the read-only novel project endpoints (M2.5.7).

The router is mounted on a minimal FastAPI application (the production
``aperag.app`` cannot be imported in the unit-test environment because the
LiteLLM disk cache is unavailable). Authentication is overridden with the
project's own ``required_user`` dependency, and the project service is bound to
the shared in-memory ``novel_session``; the router, service, repository and
models are the real implementations.
"""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from aperag.db.models import Role, User
from aperag.exception_handlers import register_exception_handlers
from aperag.exceptions import NovelProjectNotFoundException
from aperag.novel.content_store import NovelContentStore
from aperag.novel.models import (
    ChapterRevision,
    NovelChapter,
    NovelProject,
    NovelProjectStatus,
)
from aperag.objectstore.local import AsyncLocal, LocalConfig
from aperag.service.chapter_document_sync_service import ChapterDocumentSyncService
from aperag.service.chapter_revision_service import ChapterRevisionService
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_project_service import NovelProjectService
from aperag.views.auth import required_user
from aperag.views.novel import get_novel_project_service
from aperag.views.novel import router as novel_router

USER = "user1"
OTHER_USER = "user2"
PROJECTS_PATH = "/api/v1/novel/projects"


# --------------------------------------------------------------------------- #
# App / client fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def app(novel_session):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[get_novel_project_service] = lambda: NovelProjectService(session=novel_session)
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
def content_store(tmp_path):
    return NovelContentStore(store=AsyncLocal(LocalConfig(root_dir=str(tmp_path))))


@pytest.fixture
def chapter_service(novel_session):
    return NovelChapterService(session=novel_session)


@pytest.fixture
def revision_service(novel_session, content_store):
    sync_service = ChapterDocumentSyncService(session=novel_session, content_store=content_store)
    return ChapterRevisionService(
        session=novel_session,
        content_store=content_store,
        document_sync_service=sync_service,
    )


async def _make_project(project_service, user_id=USER, title="Novel", **kwargs):
    return await project_service.create_project(user_id=user_id, title=title, **kwargs)


# --------------------------------------------------------------------------- #
# Project creation
# --------------------------------------------------------------------------- #
async def test_create_project_returns_created_project(client, app, project_service):
    _login(app)

    response = await client.post(
        PROJECTS_PATH,
        json={
            "title": "  Alpha  ",
            "description": "A story",
            "genre": "fantasy",
            "settings": {"tone": "dark", "nested": {"level": 2}},
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"].startswith("np")
    assert body["title"] == "Alpha"
    assert body["description"] == "A story"
    assert body["genre"] == "fantasy"
    assert body["status"] == "DRAFT"
    # A project is created together with its dedicated Document collection.
    assert body["collection_id"].startswith("col")
    assert body["settings"] == {"tone": "dark", "nested": {"level": 2}}
    assert body["gmt_created"]
    assert body["gmt_updated"]
    assert "user_id" not in body
    assert "gmt_deleted" not in body

    stored = await project_service.get_project(body["id"], USER)
    assert stored.user_id == USER
    with pytest.raises(NovelProjectNotFoundException):
        await project_service.get_project(body["id"], OTHER_USER)

    detail = await client.get(f"{PROJECTS_PATH}/{body['id']}")
    assert detail.status_code == 200
    assert detail.json()["id"] == body["id"]


async def test_create_project_with_only_title_uses_defaults(client, app):
    _login(app)

    response = await client.post(PROJECTS_PATH, json={"title": "Minimal"})

    assert response.status_code == 200
    body = response.json()
    assert body["description"] is None
    assert body["genre"] is None
    assert body["settings"] == {}
    assert body["status"] == "DRAFT"


async def test_create_project_requires_authentication(client):
    response = await client.post(PROJECTS_PATH, json={"title": "Alpha"})

    assert response.status_code == 401


async def test_create_project_requires_title(client, app):
    _login(app)

    missing = await client.post(PROJECTS_PATH, json={"description": "No title"})
    empty = await client.post(PROJECTS_PATH, json={"title": ""})
    whitespace = await client.post(PROJECTS_PATH, json={"title": "   "})
    too_long = await client.post(PROJECTS_PATH, json={"title": "x" * 257})

    assert missing.status_code == 422
    assert empty.status_code == 422
    assert whitespace.status_code == 400
    assert whitespace.json()["error_code"] == "INVALID_PARAMETER"
    assert too_long.status_code == 422


async def test_create_project_ignores_attempts_to_set_other_owner(client, app, project_service):
    _login(app)

    response = await client.post(
        PROJECTS_PATH,
        json={"title": "Steal", "user_id": OTHER_USER},
    )

    assert response.status_code == 422
    _, other_total = await project_service.list_projects(OTHER_USER)
    assert other_total == 0


async def test_create_project_rejects_client_controlled_status(client, app):
    _login(app)

    response = await client.post(
        PROJECTS_PATH,
        json={"title": "Alpha", "status": "ACTIVE"},
    )

    assert response.status_code == 422


async def test_create_project_rejects_invalid_settings(client, app):
    _login(app)

    as_list = await client.post(
        PROJECTS_PATH,
        json={"title": "Alpha", "settings": ["not", "an", "object"]},
    )
    as_string = await client.post(
        PROJECTS_PATH,
        json={"title": "Alpha", "settings": "dark"},
    )

    assert as_list.status_code == 422
    assert as_string.status_code == 422


# --------------------------------------------------------------------------- #
# Project update
# --------------------------------------------------------------------------- #
async def test_update_project_title_trims_and_preserves_other_fields(client, app, project_service):
    project = await _make_project(
        project_service,
        title="Alpha",
        description="Old description",
        genre="fantasy",
        settings={"tone": "dark"},
    )
    _login(app)

    response = await client.patch(
        f"{PROJECTS_PATH}/{project.id}",
        json={"title": "  Beta  "},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == project.id
    assert body["title"] == "Beta"
    assert body["description"] == "Old description"
    assert body["genre"] == "fantasy"
    assert body["settings"] == {"tone": "dark"}
    assert body["status"] == "DRAFT"
    assert "user_id" not in body
    assert "gmt_deleted" not in body


async def test_update_project_description_and_genre(client, app, project_service):
    project = await _make_project(project_service, title="Alpha", description="Old", genre="fantasy")
    _login(app)

    response = await client.patch(
        f"{PROJECTS_PATH}/{project.id}",
        json={"description": "New description", "genre": "sci-fi"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "Alpha"
    assert body["description"] == "New description"
    assert body["genre"] == "sci-fi"


async def test_update_project_settings(client, app, project_service):
    project = await _make_project(project_service, title="Alpha")
    _login(app)

    response = await client.patch(
        f"{PROJECTS_PATH}/{project.id}",
        json={"settings": {"tone": "light", "nested": {"level": 2}}},
    )

    assert response.status_code == 200
    assert response.json()["settings"] == {
        "tone": "light",
        "nested": {"level": 2},
    }


async def test_update_project_only_changes_submitted_fields(client, app, project_service):
    project = await _make_project(
        project_service,
        title="Alpha",
        description="Old",
        genre="fantasy",
        settings={"tone": "dark"},
    )
    _login(app)

    response = await client.patch(
        f"{PROJECTS_PATH}/{project.id}",
        json={"genre": "mystery"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "Alpha"
    assert body["description"] == "Old"
    assert body["settings"] == {"tone": "dark"}
    assert body["genre"] == "mystery"


async def test_update_project_explicit_null_clears_optional_fields(client, app, project_service):
    project = await _make_project(
        project_service,
        title="Alpha",
        description="Old",
        genre="fantasy",
        settings={"tone": "dark"},
    )
    _login(app)

    response = await client.patch(
        f"{PROJECTS_PATH}/{project.id}",
        json={"description": None, "genre": None},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["description"] is None
    assert body["genre"] is None
    assert body["title"] == "Alpha"
    assert body["settings"] == {"tone": "dark"}


async def test_update_project_null_settings_normalizes_to_empty_object(client, app, project_service):
    project = await _make_project(project_service, title="Alpha", settings={"tone": "dark"})
    _login(app)

    response = await client.patch(
        f"{PROJECTS_PATH}/{project.id}",
        json={"settings": None},
    )

    assert response.status_code == 200
    assert response.json()["settings"] == {}


async def test_update_project_validates_title_and_genre(client, app, project_service):
    project = await _make_project(project_service, title="Alpha")
    _login(app)

    empty = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"title": ""})
    whitespace = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"title": "   "})
    null_title = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"title": None})
    too_long = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"title": "x" * 257})
    genre_too_long = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"genre": "g" * 65})

    assert empty.status_code == 422
    assert whitespace.status_code == 400
    assert whitespace.json()["error_code"] == "INVALID_PARAMETER"
    assert null_title.status_code == 422
    assert too_long.status_code == 422
    assert genre_too_long.status_code == 422


async def test_update_project_rejects_invalid_settings(client, app, project_service):
    project = await _make_project(project_service, title="Alpha")
    _login(app)

    as_list = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"settings": ["dark"]})
    as_string = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"settings": "dark"})

    assert as_list.status_code == 422
    assert as_string.status_code == 422


async def test_update_project_rejects_controlled_fields(client, app, project_service):
    project = await _make_project(project_service, title="Alpha")
    _login(app)

    for payload in (
        {"status": "ACTIVE"},
        {"user_id": OTHER_USER},
        {"id": "np-other"},
        {"gmt_created": "2026-12-21T00:00:00Z"},
    ):
        response = await client.patch(f"{PROJECTS_PATH}/{project.id}", json=payload)
        assert response.status_code == 422

    stored = await project_service.get_project(project.id, USER)
    assert stored.title == "Alpha"
    assert stored.status in ("DRAFT", NovelProjectStatus.DRAFT)
    # The dedicated collection created with the project is never detached.
    assert stored.collection_id is not None


async def test_update_project_rejects_null_collection_id(client, app, project_service):
    """A project keeps its knowledge base: an explicit null is a client error."""
    project = await _make_project(project_service, title="Alpha")
    _login(app)

    response = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"collection_id": None})

    assert response.status_code == 422
    stored = await project_service.get_project(project.id, USER)
    assert stored.collection_id is not None


async def test_update_project_rejects_unusable_collection(client, app, project_service, novel_session):
    project = await _make_project(project_service, title="Alpha")
    _login(app)

    # Unknown / foreign collection ids are indistinguishable from a missing one.
    response = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"collection_id": "col-missing"})
    assert response.status_code == 400
    assert response.json()["error_code"] == "NOVEL_INVALID_OPERATION"

    stored = await project_service.get_project(project.id, USER)
    assert stored.collection_id != "col-missing"


async def test_update_project_requires_authentication(client, project_service):
    project = await _make_project(project_service, title="Alpha")

    response = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"title": "Beta"})

    assert response.status_code == 401


async def test_update_project_missing_returns_404(client, app):
    _login(app)

    response = await client.patch(f"{PROJECTS_PATH}/npmissing", json={"title": "Beta"})

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_update_project_rejects_non_owner(client, app, project_service):
    project = await _make_project(project_service, title="Alpha")
    _login(app, OTHER_USER)

    response = await client.patch(f"{PROJECTS_PATH}/{project.id}", json={"title": "Hijacked"})

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"
    stored = await project_service.get_project(project.id, USER)
    assert stored.title == "Alpha"


# --------------------------------------------------------------------------- #
# Project deletion
# --------------------------------------------------------------------------- #
async def test_delete_project_soft_deletes_and_hides_it(client, app, project_service, novel_session):
    project = await _make_project(project_service, title="Alpha")
    _login(app)

    response = await client.delete(f"{PROJECTS_PATH}/{project.id}")

    assert response.status_code == 204
    assert response.content == b""

    listed = await client.get(PROJECTS_PATH)
    assert listed.json()["total"] == 0

    detail = await client.get(f"{PROJECTS_PATH}/{project.id}")
    assert detail.status_code == 404
    assert detail.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"

    result = await novel_session.execute(select(NovelProject).where(NovelProject.id == project.id))
    stored = result.scalars().first()
    assert stored is not None
    assert stored.gmt_deleted is not None


async def test_delete_project_twice_returns_404(client, app, project_service):
    project = await _make_project(project_service, title="Alpha")
    _login(app)

    first = await client.delete(f"{PROJECTS_PATH}/{project.id}")
    second = await client.delete(f"{PROJECTS_PATH}/{project.id}")

    assert first.status_code == 204
    assert second.status_code == 404
    assert second.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_delete_project_requires_authentication(client, project_service):
    project = await _make_project(project_service, title="Alpha")

    response = await client.delete(f"{PROJECTS_PATH}/{project.id}")

    assert response.status_code == 401
    stored = await project_service.get_project(project.id, USER)
    assert stored.gmt_deleted is None


async def test_delete_project_missing_returns_404(client, app):
    _login(app)

    response = await client.delete(f"{PROJECTS_PATH}/npmissing")

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_delete_project_rejects_non_owner(client, app, project_service):
    project = await _make_project(project_service, title="Alpha")
    _login(app, OTHER_USER)

    response = await client.delete(f"{PROJECTS_PATH}/{project.id}")

    assert response.status_code == 404
    stored = await project_service.get_project(project.id, USER)
    assert stored.gmt_deleted is None
    assert stored.title == "Alpha"


async def test_delete_project_cannot_target_another_owner(client, app, project_service):
    foreign = await _make_project(project_service, user_id=OTHER_USER, title="Other")
    _login(app)

    response = await client.delete(f"{PROJECTS_PATH}/{foreign.id}", params={"user_id": OTHER_USER})

    assert response.status_code == 404
    stored = await project_service.get_project(foreign.id, OTHER_USER)
    assert stored.gmt_deleted is None


async def test_delete_project_preserves_chapters_and_revisions(
    client,
    app,
    project_service,
    chapter_service,
    revision_service,
    novel_session,
):
    project = await _make_project(project_service, title="Alpha")
    chapter = await chapter_service.create_chapter(project.id, USER, title="Chapter 1")
    revision = await revision_service.save_revision(chapter.id, USER, "Hello world")
    _login(app)

    response = await client.delete(f"{PROJECTS_PATH}/{project.id}")

    assert response.status_code == 204

    chapters = (
        (await novel_session.execute(select(NovelChapter).where(NovelChapter.project_id == project.id))).scalars().all()
    )
    revisions = (
        (await novel_session.execute(select(ChapterRevision).where(ChapterRevision.id == revision.id))).scalars().all()
    )

    assert len(chapters) == 1
    assert chapters[0].gmt_deleted is None
    assert chapters[0].current_revision_id == revision.id
    assert len(revisions) == 1
    assert revisions[0].id == revision.id


# --------------------------------------------------------------------------- #
# Project list
# --------------------------------------------------------------------------- #
async def test_list_projects_default_pagination(client, app, project_service):
    await _make_project(project_service, title="Alpha")
    await _make_project(project_service, title="Beta")
    _login(app)

    response = await client.get(PROJECTS_PATH)

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["total_pages"] == 1
    assert body["has_next"] is False
    assert body["has_prev"] is False
    assert {item["title"] for item in body["items"]} == {"Alpha", "Beta"}


async def test_list_projects_custom_pagination_and_second_page(client, app, project_service):
    for title in ("A", "B", "C"):
        await _make_project(project_service, title=title)
    _login(app)

    first = await client.get(PROJECTS_PATH, params={"page": 1, "page_size": 2})
    assert first.status_code == 200
    first_body = first.json()
    assert len(first_body["items"]) == 2
    assert first_body["total"] == 3
    assert first_body["total_pages"] == 2
    assert first_body["has_next"] is True
    assert first_body["has_prev"] is False

    second = await client.get(PROJECTS_PATH, params={"page": 2, "page_size": 2})
    assert second.status_code == 200
    second_body = second.json()
    assert len(second_body["items"]) == 1
    assert second_body["page"] == 2
    assert second_body["total"] == 3
    assert second_body["total_pages"] == 2
    assert second_body["has_next"] is False
    assert second_body["has_prev"] is True


async def test_list_projects_filters_by_status(client, app, project_service):
    draft = await _make_project(project_service, title="Draft")
    active = await _make_project(project_service, title="Active")
    await project_service.update_project(active.id, USER, status=NovelProjectStatus.ACTIVE)
    _login(app)

    response = await client.get(PROJECTS_PATH, params={"status": "ACTIVE"})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == active.id
    assert body["items"][0]["status"] == "ACTIVE"

    draft_response = await client.get(PROJECTS_PATH, params={"status": "DRAFT"})
    assert draft_response.json()["total"] == 1
    assert draft_response.json()["items"][0]["id"] == draft.id

    archived_response = await client.get(PROJECTS_PATH, params={"status": "ARCHIVED"})
    assert archived_response.json()["total"] == 0
    assert archived_response.json()["total_pages"] == 1


async def test_list_projects_rejects_invalid_status(client, app):
    _login(app)

    response = await client.get(PROJECTS_PATH, params={"status": "UNKNOWN"})

    assert response.status_code == 400
    body = response.json()
    assert body["error_code"] == "INVALID_PARAMETER"
    assert "status" in body["message"]


@pytest.mark.parametrize("params", [{"page": 0}, {"page_size": 0}, {"page_size": 101}])
async def test_list_projects_rejects_invalid_pagination(client, app, params):
    _login(app)

    response = await client.get(PROJECTS_PATH, params=params)

    assert response.status_code == 400
    assert response.json()["error_code"] == "INVALID_PARAMETER"


async def test_list_projects_isolates_users(client, app, project_service):
    own = await _make_project(project_service, title="Own")
    await _make_project(project_service, user_id=OTHER_USER, title="Other")
    _login(app)

    response = await client.get(PROJECTS_PATH)

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [own.id]


async def test_list_projects_excludes_soft_deleted(client, app, project_service):
    keep = await _make_project(project_service, title="Keep")
    removed = await _make_project(project_service, title="Removed")
    await project_service.delete_project(removed.id, USER)
    _login(app)

    response = await client.get(PROJECTS_PATH)

    body = response.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [keep.id]


async def test_list_projects_empty_structure(client, app):
    _login(app)

    response = await client.get(PROJECTS_PATH)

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


async def test_list_projects_does_not_leak_internal_fields(client, app, project_service):
    await _make_project(project_service, title="Alpha")
    _login(app)

    body = (await client.get(PROJECTS_PATH)).json()
    item = body["items"][0]

    assert "user_id" not in item
    assert "gmt_deleted" not in item
    assert "settings" not in item


async def test_list_projects_requires_authentication(client):
    response = await client.get(PROJECTS_PATH)

    assert response.status_code == 401


# --------------------------------------------------------------------------- #
# Project detail
# --------------------------------------------------------------------------- #
async def test_get_project_returns_owner_project(client, app, project_service):
    project = await _make_project(
        project_service,
        title="Alpha",
        description="A story",
        genre="fantasy",
        settings={"tone": "dark"},
    )
    _login(app)

    response = await client.get(f"{PROJECTS_PATH}/{project.id}")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == project.id
    assert body["title"] == "Alpha"
    assert body["description"] == "A story"
    assert body["genre"] == "fantasy"
    assert body["status"] == "DRAFT"
    assert body["collection_id"] is not None
    assert body["settings"] == {"tone": "dark"}
    assert body["gmt_created"]
    assert body["gmt_updated"]
    assert "user_id" not in body
    assert "gmt_deleted" not in body


async def test_get_project_rejects_non_owner(client, app, project_service):
    project = await _make_project(project_service, title="Alpha")
    _login(app, OTHER_USER)

    response = await client.get(f"{PROJECTS_PATH}/{project.id}")

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_get_project_missing_returns_404(client, app):
    _login(app)

    response = await client.get(f"{PROJECTS_PATH}/npmissing")

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_get_project_soft_deleted_returns_404(client, app, project_service):
    project = await _make_project(project_service, title="Alpha")
    await project_service.delete_project(project.id, USER)
    _login(app)

    response = await client.get(f"{PROJECTS_PATH}/{project.id}")

    assert response.status_code == 404


async def test_get_project_requires_authentication(client, project_service):
    project = await _make_project(project_service, title="Alpha")

    response = await client.get(f"{PROJECTS_PATH}/{project.id}")

    assert response.status_code == 401


async def test_get_project_normalizes_null_and_legacy_settings(client, app, novel_session):
    null_settings = NovelProject(user_id=USER, title="Null settings", settings=None)
    legacy_settings = NovelProject(
        user_id=USER,
        title="Legacy settings",
        settings=["not", "an", "object"],
    )
    novel_session.add_all([null_settings, legacy_settings])
    await novel_session.commit()
    _login(app)

    null_response = await client.get(f"{PROJECTS_PATH}/{null_settings.id}")
    legacy_response = await client.get(f"{PROJECTS_PATH}/{legacy_settings.id}")

    assert null_response.status_code == 200
    assert null_response.json()["settings"] == {}
    assert legacy_response.status_code == 200
    assert legacy_response.json()["settings"] == {}
