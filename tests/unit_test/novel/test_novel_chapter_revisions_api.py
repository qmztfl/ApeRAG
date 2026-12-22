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

"""API tests for the novel chapter revision history endpoint (M2.5.25)."""

import httpx
import pytest
from fastapi import FastAPI

from aperag.db.models import Role, User
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.content_store import NovelContentStore
from aperag.novel.diff import sha256_hex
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


def _revisions_path(project_id: str, chapter_id: str) -> str:
    return f"{_chapters_path(project_id)}/{chapter_id}/revisions"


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


EXPECTED_KEYS = {
    "id",
    "chapter_id",
    "revision_number",
    "content_hash",
    "content_format",
    "word_count",
    "change_summary",
    "source_type",
    "created_by",
    "gmt_created",
}


# --------------------------------------------------------------------------- #
# Normal reads
# --------------------------------------------------------------------------- #
async def test_list_revisions_returns_newest_first(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "v1", change_summary="first")
    second = await revision_service.save_revision(
        chapter.id, USER, "v2", base_revision_id=first.id, change_summary="second"
    )
    _login(app)

    response = await client.get(_revisions_path(project.id, chapter.id))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"items", "total", "page", "page_size", "total_pages", "has_next", "has_prev"}
    assert body["total"] == 2
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["total_pages"] == 1
    assert body["has_next"] is False
    assert body["has_prev"] is False
    assert [item["id"] for item in body["items"]] == [second.id, first.id]
    assert [item["revision_number"] for item in body["items"]] == [2, 1]

    newest = body["items"][0]
    assert set(newest) == EXPECTED_KEYS
    assert newest["chapter_id"] == chapter.id
    assert newest["content_hash"] == sha256_hex("v2")
    assert newest["content_format"] == "markdown"
    assert newest["word_count"] == 1
    assert newest["change_summary"] == "second"
    assert newest["source_type"] == "MANUAL"
    assert newest["created_by"] == USER
    assert newest["gmt_created"]
    # Storage internals are never exposed.
    assert second.content_path not in response.text
    assert "content_path" not in newest


async def test_revision_history_paginates_without_overlap(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "v1")
    second = await revision_service.save_revision(chapter.id, USER, "v2", base_revision_id=first.id)
    third = await revision_service.save_revision(chapter.id, USER, "v3", base_revision_id=second.id)
    _login(app)

    page_one = await client.get(_revisions_path(project.id, chapter.id), params={"page_size": 2})
    page_two = await client.get(_revisions_path(project.id, chapter.id), params={"page": 2, "page_size": 2})

    assert page_one.status_code == 200
    assert [item["id"] for item in page_one.json()["items"]] == [third.id, second.id]
    assert page_one.json()["total"] == 3
    assert page_one.json()["total_pages"] == 2
    assert page_one.json()["has_next"] is True
    assert page_one.json()["has_prev"] is False

    assert page_two.status_code == 200
    assert [item["id"] for item in page_two.json()["items"]] == [first.id]
    assert page_two.json()["has_next"] is False
    assert page_two.json()["has_prev"] is True

    ids_one = {item["id"] for item in page_one.json()["items"]}
    ids_two = {item["id"] for item in page_two.json()["items"]}
    assert ids_one.isdisjoint(ids_two)


async def test_page_beyond_the_last_page_is_empty(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    await revision_service.save_revision(chapter.id, USER, "v1")
    _login(app)

    response = await client.get(_revisions_path(project.id, chapter.id), params={"page": 5})

    assert response.status_code == 200
    body = response.json()
    assert body["items"] == []
    assert body["total"] == 1
    assert body["has_prev"] is True
    assert body["has_next"] is False


async def test_empty_history_returns_empty_items(client, app, project_service, chapter_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.get(_revisions_path(project.id, chapter.id))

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


async def test_chapters_have_independent_histories(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter_one = await _make_chapter(chapter_service, project.id, title="One")
    chapter_two = await _make_chapter(chapter_service, project.id, title="Two")
    one_v1 = await revision_service.save_revision(chapter_one.id, USER, "one-v1")
    one_v2 = await revision_service.save_revision(chapter_one.id, USER, "one-v2", base_revision_id=one_v1.id)
    two_v1 = await revision_service.save_revision(chapter_two.id, USER, "two-v1")
    _login(app)

    first = await client.get(_revisions_path(project.id, chapter_one.id))
    second = await client.get(_revisions_path(project.id, chapter_two.id))

    assert [item["id"] for item in first.json()["items"]] == [one_v2.id, one_v1.id]
    assert [item["revision_number"] for item in first.json()["items"]] == [2, 1]
    assert [item["id"] for item in second.json()["items"]] == [two_v1.id]
    assert [item["revision_number"] for item in second.json()["items"]] == [1]


# --------------------------------------------------------------------------- #
# Security
# --------------------------------------------------------------------------- #
async def test_revision_history_requires_authentication(client, project_service, chapter_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)

    response = await client.get(_revisions_path(project.id, chapter.id))

    assert response.status_code == 401


async def test_revision_history_rejects_non_owner(client, app, project_service, chapter_service, revision_service):
    foreign = await _make_project(project_service, user_id=OTHER_USER, title="Foreign")
    chapter = await _make_chapter(chapter_service, foreign.id, user_id=OTHER_USER)
    revision = await revision_service.save_revision(chapter.id, OTHER_USER, "secret body")
    _login(app)

    response = await client.get(_revisions_path(foreign.id, chapter.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"
    assert revision.id not in response.text


async def test_revision_history_missing_project_returns_404(client, app):
    _login(app)

    response = await client.get(_revisions_path("npmissing", "nc-missing"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_revision_history_missing_chapter_returns_404(client, app, project_service):
    project = await _make_project(project_service)
    _login(app)

    response = await client.get(_revisions_path(project.id, "ncmissing"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"


async def test_revision_history_rejects_chapter_from_another_project(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service, title="Alpha")
    other = await _make_project(project_service, title="Beta")
    foreign_chapter = await _make_chapter(chapter_service, other.id, title="Elsewhere")
    revision = await revision_service.save_revision(foreign_chapter.id, USER, "elsewhere")
    _login(app)

    response = await client.get(_revisions_path(project.id, foreign_chapter.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"
    assert revision.id not in response.text


async def test_revision_history_ignores_client_supplied_user_id(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    foreign = await _make_project(project_service, user_id=OTHER_USER, title="Foreign")
    foreign_chapter = await _make_chapter(chapter_service, foreign.id, user_id=OTHER_USER)
    await revision_service.save_revision(foreign_chapter.id, OTHER_USER, "secret")
    revision = await revision_service.save_revision(chapter.id, USER, "mine")
    _login(app)

    own = await client.get(_revisions_path(project.id, chapter.id), params={"user_id": OTHER_USER})
    hijack = await client.get(_revisions_path(foreign.id, foreign_chapter.id), params={"user_id": OTHER_USER})

    assert own.status_code == 200
    assert [item["id"] for item in own.json()["items"]] == [revision.id]
    assert hijack.status_code == 404
    assert "items" not in hijack.json()


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"page": -1},
        {"page_size": 0},
        {"page_size": 101},
    ],
)
async def test_revision_history_rejects_invalid_pagination(client, app, project_service, chapter_service, params):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.get(_revisions_path(project.id, chapter.id), params=params)

    assert response.status_code == 400
    assert response.json()["error_code"] == "INVALID_PARAMETER"


async def test_revision_history_rejects_non_integer_pagination(client, app, project_service, chapter_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.get(_revisions_path(project.id, chapter.id), params={"page": "abc"})

    assert response.status_code == 422
