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

"""API tests for reading a single historical chapter revision (M2.5.27)."""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from aperag.db.models import Role, User
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.content_store import NovelContentStore
from aperag.novel.diff import sha256_hex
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


def _revision_content_path(project_id: str, chapter_id: str, revision_id: str) -> str:
    return f"{_chapters_path(project_id)}/{chapter_id}/revisions/{revision_id}/content"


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


EXPECTED_KEYS = {
    "chapter_id",
    "revision_id",
    "revision_number",
    "content",
    "content_format",
    "word_count",
    "content_hash",
    "gmt_created",
}


async def test_read_historical_revision_content(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "First body")
    second = await revision_service.save_revision(chapter.id, USER, "Second body", base_revision_id=first.id)
    _login(app)

    response = await client.get(_revision_content_path(project.id, chapter.id, first.id))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == EXPECTED_KEYS
    assert body["chapter_id"] == chapter.id
    assert body["revision_id"] == first.id
    assert body["revision_number"] == 1
    assert body["content"] == "First body"
    assert body["content_format"] == "markdown"
    assert body["word_count"] == 2
    assert body["content_hash"] == sha256_hex("First body")
    assert body["gmt_created"]
    # Storage internals are never exposed.
    assert first.content_path not in response.text
    assert "content_path" not in body
    # The newest revision is untouched.
    assert second.revision_number == 2


async def test_read_current_revision_content(client, app, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    await revision_service.save_revision(chapter.id, USER, "First body")
    current = await revision_service.save_revision(
        chapter.id,
        USER,
        "Second body",
        base_revision_id=(await revision_service.get_current_revision(chapter.id, USER)).id,
    )
    _login(app)

    response = await client.get(_revision_content_path(project.id, chapter.id, current.id))

    assert response.status_code == 200
    assert response.json()["content"] == "Second body"
    assert response.json()["revision_number"] == 2


async def test_read_revision_requires_authentication(client, project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    revision = await revision_service.save_revision(chapter.id, USER, "Secret")

    response = await client.get(_revision_content_path(project.id, chapter.id, revision.id))

    assert response.status_code == 401
    assert "Secret" not in response.text


async def test_read_revision_rejects_non_owner(client, app, project_service, chapter_service, revision_service):
    foreign = await _make_project(project_service, user_id=OTHER_USER, title="Foreign")
    chapter = await _make_chapter(chapter_service, foreign.id, user_id=OTHER_USER)
    revision = await revision_service.save_revision(chapter.id, OTHER_USER, "Secret")
    _login(app)

    response = await client.get(_revision_content_path(foreign.id, chapter.id, revision.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"
    assert "Secret" not in response.text


async def test_read_missing_revision_returns_404(client, app, project_service, chapter_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    _login(app)

    response = await client.get(_revision_content_path(project.id, chapter.id, "crmissing"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"


async def test_read_missing_chapter_returns_404(client, app, project_service):
    project = await _make_project(project_service)
    _login(app)

    response = await client.get(_revision_content_path(project.id, "ncmissing", "cr-1"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"


async def test_read_revision_rejects_chapter_from_another_project(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service, title="Alpha")
    other = await _make_project(project_service, title="Beta")
    foreign_chapter = await _make_chapter(chapter_service, other.id, title="Elsewhere")
    revision = await revision_service.save_revision(foreign_chapter.id, USER, "Secret")
    _login(app)

    response = await client.get(_revision_content_path(project.id, foreign_chapter.id, revision.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"
    assert "Secret" not in response.text


async def test_read_revision_from_another_chapter_returns_404(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service)
    chapter_one = await _make_chapter(chapter_service, project.id, title="One")
    chapter_two = await _make_chapter(chapter_service, project.id, title="Two")
    foreign_revision = await revision_service.save_revision(chapter_two.id, USER, "Other secret")
    _login(app)

    response = await client.get(_revision_content_path(project.id, chapter_one.id, foreign_revision.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"
    assert "Other secret" not in response.text


async def test_read_revision_with_missing_object_reports_incomplete_data(
    client, app, project_service, chapter_service, revision_service, content_store
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    revision = await revision_service.save_revision(chapter.id, USER, "Body")
    await content_store.delete_content(revision.content_path)
    _login(app)

    response = await client.get(_revision_content_path(project.id, chapter.id, revision.id))

    assert response.status_code == 400
    assert response.json()["error_code"] == "NOVEL_INVALID_OPERATION"
    assert revision.content_path not in response.text


async def test_reading_a_revision_is_side_effect_free(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "First body")
    current = await revision_service.save_revision(chapter.id, USER, "Second body", base_revision_id=first.id)
    revisions_before = await _revision_count(novel_session)
    _login(app)

    history = await client.get(_revision_content_path(project.id, chapter.id, first.id))
    detail = await client.get(f"{_chapters_path(project.id)}/{chapter.id}")

    assert history.status_code == 200
    assert await _revision_count(novel_session) == revisions_before
    assert detail.json()["current_revision_id"] == current.id
    assert detail.json()["current_revision_id"] != first.id
