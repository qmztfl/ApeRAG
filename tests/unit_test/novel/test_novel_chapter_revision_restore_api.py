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

"""API tests for restoring a historical chapter revision (M2.5.30)."""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from aperag.db.models import Role, User
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.content_store import NovelContentStore
from aperag.novel.diff import sha256_hex
from aperag.novel.models import ChapterRevision
from aperag.novel.repositories import REVISION_WRITE_CONFLICT, RevisionWriteResult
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


def _chapters_path(project_id: str) -> str:
    return f"{PROJECTS_PATH}/{project_id}/chapters"


def _restore_path(project_id: str, chapter_id: str, revision_id: str) -> str:
    return f"{_chapters_path(project_id)}/{chapter_id}/revisions/{revision_id}/restore"


def _history_path(project_id: str, chapter_id: str) -> str:
    return f"{_chapters_path(project_id)}/{chapter_id}/revisions"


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


async def _revision_count(novel_session, chapter_id: str) -> int:
    return await novel_session.scalar(
        select(func.count(ChapterRevision.id)).where(ChapterRevision.chapter_id == chapter_id)
    )


async def _seed(project_service, chapter_service, revision_service):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    first = await revision_service.save_revision(chapter.id, USER, "First body", change_summary="first")
    second = await revision_service.save_revision(chapter.id, USER, "Second body", base_revision_id=first.id)
    return project, chapter, first, second


# --------------------------------------------------------------------------- #
# Successful restore
# --------------------------------------------------------------------------- #
async def test_restore_creates_a_new_current_revision(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project, chapter, first, second = await _seed(project_service, chapter_service, revision_service)
    _login(app)

    response = await client.post(_restore_path(project.id, chapter.id, first.id))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == EXPECTED_KEYS
    assert body["chapter_id"] == chapter.id
    assert body["revision_id"] not in {first.id, second.id}
    assert body["revision_number"] == 3
    assert body["current_revision_id"] == body["revision_id"]
    assert body["word_count"] == 2
    assert body["content_hash"] == sha256_hex("First body")
    assert body["created_by"] == USER
    assert body["gmt_created"]
    assert body["document_sync_status"]

    content = await client.get(_revision_content_path(project.id, chapter.id, body["revision_id"]))
    assert content.json()["content"] == "First body"

    assert await _revision_count(novel_session, chapter.id) == 3


async def test_restore_records_a_restore_revision_in_the_history(
    client, app, project_service, chapter_service, revision_service
):
    project, chapter, first, second = await _seed(project_service, chapter_service, revision_service)
    _login(app)

    restored = await client.post(_restore_path(project.id, chapter.id, first.id))
    history = await client.get(_history_path(project.id, chapter.id))

    restored_id = restored.json()["revision_id"]
    items = history.json()["items"]
    assert [item["id"] for item in items] == [restored_id, second.id, first.id]
    assert [item["revision_number"] for item in items] == [3, 2, 1]
    assert items[0]["source_type"] == "RESTORE"
    assert items[0]["change_summary"] == "Rollback to revision 1"
    assert items[0]["content_hash"] == sha256_hex("First body")


async def test_restore_keeps_the_original_revisions_untouched(
    client, app, project_service, chapter_service, revision_service
):
    project, chapter, first, second = await _seed(project_service, chapter_service, revision_service)
    _login(app)

    await client.post(_restore_path(project.id, chapter.id, first.id))

    first_body = await client.get(_revision_content_path(project.id, chapter.id, first.id))
    second_body = await client.get(_revision_content_path(project.id, chapter.id, second.id))
    assert first_body.json()["content"] == "First body"
    assert first_body.json()["revision_number"] == 1
    assert second_body.json()["content"] == "Second body"
    assert second_body.json()["revision_number"] == 2

    detail = await client.get(f"{_chapters_path(project.id)}/{chapter.id}")
    detail_body = detail.json()
    assert detail_body["current_revision_id"] != second.id
    # The restore pointer must match the newest revision in the history.
    history = await client.get(_history_path(project.id, chapter.id))
    assert detail_body["current_revision_id"] == history.json()["items"][0]["id"]


async def test_restore_accepts_a_custom_change_summary(client, app, project_service, chapter_service, revision_service):
    project, chapter, first, _second = await _seed(project_service, chapter_service, revision_service)
    _login(app)

    response = await client.post(
        _restore_path(project.id, chapter.id, first.id),
        json={"change_summary": "Restored opening scene"},
    )
    history = await client.get(_history_path(project.id, chapter.id))

    assert response.status_code == 200
    assert history.json()["items"][0]["change_summary"] == "Restored opening scene"


async def test_restore_of_the_current_body_is_a_no_op(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project, chapter, _first, second = await _seed(project_service, chapter_service, revision_service)
    _login(app)

    response = await client.post(_restore_path(project.id, chapter.id, second.id))
    history = await client.get(_history_path(project.id, chapter.id))

    assert response.status_code == 200
    # save_revision de-duplicates identical bodies: the current revision is
    # returned unchanged and no RESTORE revision is created.
    assert response.json()["revision_id"] == second.id
    assert response.json()["revision_number"] == 2
    assert response.json()["current_revision_id"] == second.id
    assert await _revision_count(novel_session, chapter.id) == 2
    assert history.json()["total"] == 2
    assert history.json()["items"][0]["source_type"] == "MANUAL"


# --------------------------------------------------------------------------- #
# Security / error handling
# --------------------------------------------------------------------------- #
async def test_restore_requires_authentication(client, project_service, chapter_service, revision_service):
    project, chapter, first, _second = await _seed(project_service, chapter_service, revision_service)

    response = await client.post(_restore_path(project.id, chapter.id, first.id))

    assert response.status_code == 401


async def test_restore_rejects_non_owner(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    foreign = await _make_project(project_service, user_id=OTHER_USER, title="Foreign")
    chapter = await _make_chapter(chapter_service, foreign.id, user_id=OTHER_USER)
    target = await revision_service.save_revision(chapter.id, OTHER_USER, "Secret body")
    _login(app)

    response = await client.post(_restore_path(foreign.id, chapter.id, target.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"
    assert await _revision_count(novel_session, chapter.id) == 1


async def test_restore_rejects_missing_revision(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project, chapter, _first, _second = await _seed(project_service, chapter_service, revision_service)
    _login(app)

    response = await client.post(_restore_path(project.id, chapter.id, "crmissing"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"
    assert await _revision_count(novel_session, chapter.id) == 2


async def test_restore_rejects_revision_from_another_chapter(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project = await _make_project(project_service)
    chapter_one = await _make_chapter(chapter_service, project.id, title="One")
    chapter_two = await _make_chapter(chapter_service, project.id, title="Two")
    target = await revision_service.save_revision(chapter_two.id, USER, "Other body")
    _login(app)

    response = await client.post(_restore_path(project.id, chapter_one.id, target.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"
    assert await _revision_count(novel_session, chapter_one.id) == 0


async def test_restore_rejects_revision_from_another_project(
    client, app, project_service, chapter_service, revision_service
):
    project = await _make_project(project_service, title="Alpha")
    other = await _make_project(project_service, title="Beta")
    chapter = await _make_chapter(chapter_service, project.id)
    other_chapter = await _make_chapter(chapter_service, other.id)
    target = await revision_service.save_revision(other_chapter.id, USER, "Other body")
    _login(app)

    response = await client.post(_restore_path(project.id, chapter.id, target.id))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"


async def test_restore_rejects_server_managed_fields(
    client, app, project_service, chapter_service, revision_service, novel_session
):
    project, chapter, first, _second = await _seed(project_service, chapter_service, revision_service)
    _login(app)

    response = await client.post(
        _restore_path(project.id, chapter.id, first.id),
        json={"source_type": "RESTORE", "created_by": OTHER_USER},
    )

    assert response.status_code == 422
    assert await _revision_count(novel_session, chapter.id) == 2


async def test_restore_maps_a_lost_optimistic_race_to_a_conflict(
    client,
    app,
    project_service,
    chapter_service,
    revision_service,
    novel_session,
    monkeypatch,
):
    project, chapter, first, second = await _seed(project_service, chapter_service, revision_service)

    async def _conflict(**_kwargs):
        return RevisionWriteResult(REVISION_WRITE_CONFLICT)

    monkeypatch.setattr(revision_service.db_ops, "create_chapter_revision_atomic", _conflict)
    _login(app)

    response = await client.post(_restore_path(project.id, chapter.id, first.id))

    assert response.status_code == 409
    assert response.json()["error_code"] == "NOVEL_CONCURRENT_MODIFICATION"
    assert await _revision_count(novel_session, chapter.id) == 2

    detail = await client.get(f"{_chapters_path(project.id)}/{chapter.id}")
    assert detail.json()["current_revision_id"] == second.id


async def test_restore_keeps_the_best_effort_document_sync_contract(
    client, app, project_service, chapter_service, revision_service, monkeypatch
):
    project, chapter, first, _second = await _seed(project_service, chapter_service, revision_service)
    calls: list[dict] = []

    async def _spy(**kwargs):
        calls.append(kwargs)
        return None

    monkeypatch.setattr(revision_service.document_sync_service, "sync_chapter_document", _spy)
    _login(app)

    response = await client.post(_restore_path(project.id, chapter.id, first.id))

    assert response.status_code == 200
    assert calls
    # The revision is already durable; sync failures must not fail the restore.
    assert calls[-1]["raise_on_failure"] is False
    assert "document_sync_status" in response.json()


# --------------------------------------------------------------------------- #
# Regression: document sync failure and the restore -> edit hand-off
# --------------------------------------------------------------------------- #
async def test_restore_persists_the_revision_even_when_document_sync_fails(
    client, app, project_service, chapter_service, revision_service
):
    project, chapter, first, _second = await _seed(project_service, chapter_service, revision_service)
    _login(app)

    response = await client.post(_restore_path(project.id, chapter.id, first.id))

    assert response.status_code == 200
    body = response.json()
    # The unit fixture project has no collection to mirror into, so the real
    # sync service fails and must only mark the chapter as FAILED.
    assert body["document_sync_status"] == "FAILED"

    content = await client.get(_revision_content_path(project.id, chapter.id, body["revision_id"]))
    assert content.json()["content"] == "First body"

    detail = await client.get(f"{_chapters_path(project.id)}/{chapter.id}")
    assert detail.json()["current_revision_id"] == body["revision_id"]

    # The chapter row records the failed mirror sync without losing the body.
    chapter_row = await chapter_service.get_project_chapter(project.id, chapter.id, USER)
    assert chapter_row.document_sync_status == "FAILED"


async def test_restore_then_edit_uses_the_restored_revision_as_base(client, app, project_service):
    project = await _make_project(project_service)
    _login(app)

    created = await client.post(_chapters_path(project.id), json={"title": "Chapter"})
    assert created.status_code == 201
    chapter_id = created.json()["id"]
    content_path = f"{_chapters_path(project.id)}/{chapter_id}/content"

    first = await client.post(content_path, json={"content": "First body", "base_revision_id": None})
    second = await client.post(
        content_path,
        json={"content": "Second body", "base_revision_id": first.json()["revision_id"]},
    )
    assert second.status_code == 200
    assert second.json()["revision_number"] == 2

    history = await client.get(_history_path(project.id, chapter_id))
    assert history.json()["total"] == 2
    old_body = await client.get(_revision_content_path(project.id, chapter_id, first.json()["revision_id"]))
    assert old_body.json()["content"] == "First body"

    restored = await client.post(_restore_path(project.id, chapter_id, first.json()["revision_id"]))
    assert restored.status_code == 200
    restored_id = restored.json()["revision_id"]

    history_after = await client.get(_history_path(project.id, chapter_id))
    assert history_after.json()["items"][0]["id"] == restored_id
    assert history_after.json()["items"][0]["source_type"] == "RESTORE"

    detail = await client.get(f"{_chapters_path(project.id)}/{chapter_id}")
    assert detail.json()["current_revision_id"] == restored_id

    # Editing after a restore must succeed against the restored revision.
    edited = await client.post(content_path, json={"content": "Third body", "base_revision_id": restored_id})
    assert edited.status_code == 200
    assert edited.json()["revision_number"] == 4

    # A stale baseline must not overwrite the newer revision.
    stale = await client.post(
        content_path,
        json={"content": "Stale body", "base_revision_id": second.json()["revision_id"]},
    )
    assert stale.status_code == 409
    assert stale.json()["error_code"] == "NOVEL_CONCURRENT_MODIFICATION"

    detail_after = await client.get(f"{_chapters_path(project.id)}/{chapter_id}")
    assert detail_after.json()["current_revision_id"] == edited.json()["revision_id"]

    # The original historical revision is still immutable and readable.
    original_again = await client.get(_revision_content_path(project.id, chapter_id, first.json()["revision_id"]))
    assert original_again.json()["content"] == "First body"
    assert original_again.json()["revision_number"] == 1
