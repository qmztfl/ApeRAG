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

"""API tests for the novel chapter content endpoint (M2.5.21).

The router is mounted on a minimal FastAPI application. Authentication is
overridden with the project's own ``required_user`` dependency, and both the
chapter and revision services are bound to the shared in-memory
``novel_session`` with a local object store, so the API, services, repository,
models and content store are the real implementations.
"""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from aperag.db.models import Role, User
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.content_store import NovelContentStore
from aperag.novel.models import ChapterRevision, NovelChapter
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


# --------------------------------------------------------------------------- #
# App / client fixtures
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
def app(novel_session, revision_service):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[get_novel_chapter_service] = lambda: NovelChapterService(
        session=novel_session
    )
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


@pytest.fixture
def chapter_service(novel_session):
    return NovelChapterService(session=novel_session)


async def _make_project(project_service, user_id=USER, title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_chapter(chapter_service, project_id, user_id=USER, title="Chapter"):
    return await chapter_service.create_chapter(project_id, user_id, title=title)


# --------------------------------------------------------------------------- #
# Content read
# --------------------------------------------------------------------------- #
async def test_read_current_content(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    revision = await revision_service.save_revision(chapter.id, USER, "Hello **world**")
    _login(app)

    response = await client.get(_content_path(project.id, chapter.id))

    assert response.status_code == 200
    assert response.json() == {
        "chapter_id": chapter.id,
        "current_revision_id": revision.id,
        "content": "Hello **world**",
    }
    # The object-store path is an internal detail and must never leak.
    assert revision.content_path not in response.text
    assert set(response.json()) == {"chapter_id", "current_revision_id", "content"}


async def test_read_chapter_without_revision_returns_empty_content(
    client, app, project_service, chapter_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.get(_content_path(project.id, chapter.id))

    assert response.status_code == 200
    assert response.json() == {
        "chapter_id": chapter.id,
        "current_revision_id": None,
        "content": None,
    }


async def test_read_content_requires_authentication(
    client, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    await revision_service.save_revision(chapter.id, USER, "Secret")

    response = await client.get(_content_path(project.id, chapter.id))

    assert response.status_code == 401


async def test_read_content_rejects_non_owner(
    client, app, project_service, chapter_service, revision_service
):
    foreign = await _make_project(project_service, user_id=OTHER_USER, title="Foreign")
    chapter = await _make_chapter(chapter_service, foreign.id, user_id=OTHER_USER)
    await revision_service.save_revision(chapter.id, OTHER_USER, "Secret")
    _login(app)

    response = await client.get(_content_path(foreign.id, chapter.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"
    assert "Secret" not in response.text


async def test_read_content_missing_project_returns_404(client, app):
    _login(app)

    response = await client.get(_content_path("npmissing", "nc-missing"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_read_content_soft_deleted_project_returns_404(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    await revision_service.save_revision(chapter.id, USER, "Secret")
    await project_service.delete_project(project.id, USER)
    _login(app)

    response = await client.get(_content_path(project.id, chapter.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"
    assert "Secret" not in response.text


async def test_read_content_missing_chapter_returns_404(client, app, project_service):
    project = await _make_project(project_service)
    _login(app)

    response = await client.get(_content_path(project.id, "ncmissing"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"


async def test_read_content_rejects_chapter_from_another_project(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service, title="Alpha")
    other = await _make_project(project_service, title="Beta")
    foreign_chapter = await _make_chapter(chapter_service, other.id, title="Elsewhere")
    await revision_service.save_revision(foreign_chapter.id, USER, "Secret")
    _login(app)

    response = await client.get(_content_path(project.id, foreign_chapter.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"
    assert "Secret" not in response.text


async def test_read_content_with_missing_object_reports_incomplete_data(
    client, app, project_service, chapter_service, revision_service, content_store
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    revision = await revision_service.save_revision(chapter.id, USER, "Hello")
    # Simulate a revision whose body object is missing from the store.
    await content_store.delete_content(revision.content_path)
    _login(app)

    response = await client.get(_content_path(project.id, chapter.id))

    assert response.status_code == 400
    assert response.json()["error_code"] == "NOVEL_INVALID_OPERATION"
    assert revision.content_path not in response.text


async def test_read_content_returns_current_revision_not_history(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "Draft one")
    await revision_service.save_revision(chapter.id, USER, "Draft two")
    _login(app)

    response = await client.get(_content_path(project.id, chapter.id))

    assert response.status_code == 200
    body = response.json()
    assert body["content"] == "Draft two"
    assert body["content"] != "Draft one"
    assert body["current_revision_id"] != first.id

    stored = (
        (await novel_session.execute(select(NovelChapter).where(NovelChapter.id == chapter.id)))
        .scalars()
        .first()
    )
    assert body["current_revision_id"] == stored.current_revision_id


async def test_read_content_does_not_write(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    await revision_service.save_revision(chapter.id, USER, "Hello")
    _login(app)

    revisions_before = await novel_session.scalar(select(func.count(ChapterRevision.id)))

    response = await client.get(_content_path(project.id, chapter.id))

    assert response.status_code == 200
    revisions_after = await novel_session.scalar(select(func.count(ChapterRevision.id)))
    assert revisions_after == revisions_before == 1


async def test_read_content_ignores_client_supplied_user_id(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    await revision_service.save_revision(chapter.id, USER, "Hello")
    _login(app)

    response = await client.get(
        _content_path(project.id, chapter.id), params={"user_id": OTHER_USER}
    )

    assert response.status_code == 200
    assert response.json()["content"] == "Hello"


async def test_content_read_is_compatible_with_detail_and_list(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    revision = await revision_service.save_revision(chapter.id, USER, "Hello")
    _login(app)

    content = await client.get(_content_path(project.id, chapter.id))
    detail = await client.get(f"{_chapters_path(project.id)}/{chapter.id}")
    listed = await client.get(_chapters_path(project.id))

    assert content.status_code == 200
    assert detail.status_code == 200
    assert detail.json()["current_revision_id"] == revision.id
    assert [item["id"] for item in listed.json()["items"]] == [chapter.id]
