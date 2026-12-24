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

"""API tests for the M2.6.3 workspace endpoints.

Covered here (one file, only the risky paths):

- volume CRUD / reorder and their project scoping;
- deleting a volume detaches its chapters instead of deleting them;
- ``volume_id: null`` on a chapter really moves it out of its volume;
- chapter delete keeps the append-only revisions;
- chapter reorder stays inside the project;
- the NovelProject <-> Document Collection lifecycle (create / initialize /
  bind conflict / delete).

The router, services, repository and models are the real implementations bound
to the shared in-memory session; only authentication and the Celery dispatch
(the collection init/cleanup tasks) are kept out of the way.
"""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from aperag.db.models import (
    Collection,
    CollectionStatus,
    CollectionType,
    Document,
    DocumentStatus,
    Role,
    User,
)
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.models import ChapterRevision, NovelChapter
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_volume_service import NovelVolumeService
from aperag.views.auth import required_user
from aperag.views.novel import get_novel_chapter_service, get_novel_project_service, get_novel_volume_service
from aperag.views.novel import router as novel_router

USER = "user1"
OTHER_USER = "user2"
PROJECTS_PATH = "/api/v1/novel/projects"


def _user(user_id: str) -> User:
    return User(
        id=user_id,
        username=user_id,
        email=f"{user_id}@example.com",
        hashed_password="not-a-real-hash",
        role=Role.RO,
        is_active=True,
    )


@pytest.fixture
def app(novel_session):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[get_novel_project_service] = lambda: NovelProjectService(session=novel_session)
    application.dependency_overrides[get_novel_chapter_service] = lambda: NovelChapterService(session=novel_session)
    application.dependency_overrides[get_novel_volume_service] = lambda: NovelVolumeService(session=novel_session)
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


@pytest.fixture
def chapter_service(novel_session):
    return NovelChapterService(session=novel_session)


@pytest.fixture
def volume_service(novel_session):
    return NovelVolumeService(session=novel_session)


@pytest.fixture(autouse=True)
def _no_background_tasks(monkeypatch):
    """Keep the tests hermetic: never publish to the Celery broker.

    Both the index reconciler nudge and the collection init/cleanup dispatch are
    fire-and-forget side effects that run *after* the database commit, so they
    are replaced instead of being allowed to hammer a broker that does not exist
    in the unit-test environment.
    """
    monkeypatch.setattr(
        "aperag.service.chapter_document_sync_service._trigger_index_reconciliation",
        lambda: None,
    )
    monkeypatch.setattr(
        "aperag.service.novel_project_service._dispatch_collection_initialization",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "aperag.service.novel_project_service._dispatch_collection_cleanup",
        lambda *args, **kwargs: None,
    )


def _login(app: FastAPI, user_id: str = USER) -> None:
    app.dependency_overrides[required_user] = lambda: _user(user_id)


# --------------------------------------------------------------------------- #
# Volumes
# --------------------------------------------------------------------------- #
async def test_volume_crud_and_reorder(client, app, project_service):
    project = await project_service.create_project(user_id=USER, title="Novel")
    _login(app)
    volumes_path = f"{PROJECTS_PATH}/{project.id}/volumes"

    first = await client.post(volumes_path, json={"title": "Vol 1", "description": "opening"})
    second = await client.post(volumes_path, json={"title": "Vol 2"})
    assert first.status_code == 201
    assert second.status_code == 201
    first_id = first.json()["id"]
    second_id = second.json()["id"]
    assert first.json()["volume_number"] == 1
    assert second.json()["volume_number"] == 2

    listed = await client.get(volumes_path)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [first_id, second_id]
    assert listed.json()["total"] == 2

    # Omitted fields are untouched, an explicit null clears the description.
    renamed = await client.patch(f"{volumes_path}/{first_id}", json={"title": "Renamed"})
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Renamed"
    assert renamed.json()["description"] == "opening"

    cleared = await client.patch(f"{volumes_path}/{first_id}", json={"description": None})
    assert cleared.status_code == 200
    assert cleared.json()["description"] is None

    reordered = await client.post(f"{volumes_path}/reorder", json={"ordered_ids": [second_id, first_id]})
    assert reordered.status_code == 200
    assert reordered.json() == {"total": 2, "updated": 2}
    listed = await client.get(volumes_path)
    assert [item["id"] for item in listed.json()["items"]] == [second_id, first_id]

    # A partial list is not a permutation and must be rejected.
    partial = await client.post(f"{volumes_path}/reorder", json={"ordered_ids": [first_id]})
    assert partial.status_code == 400

    deleted = await client.delete(f"{volumes_path}/{second_id}")
    assert deleted.status_code == 204
    listed = await client.get(volumes_path)
    assert [item["id"] for item in listed.json()["items"]] == [first_id]


async def test_volume_operations_are_project_scoped(client, app, project_service, volume_service):
    project = await project_service.create_project(user_id=USER, title="P1")
    other = await project_service.create_project(user_id=USER, title="P2")
    foreign_volume = await volume_service.create_volume(other.id, USER, title="Other")

    _login(app)
    # The volume exists and is owned by the user, but not by the project in the URL.
    patched = await client.patch(f"{PROJECTS_PATH}/{project.id}/volumes/{foreign_volume.id}", json={"title": "Nope"})
    assert patched.status_code == 404
    assert patched.json()["error_code"] == "NOVEL_VOLUME_NOT_FOUND"

    deleted = await client.delete(f"{PROJECTS_PATH}/{project.id}/volumes/{foreign_volume.id}")
    assert deleted.status_code == 404

    # Another user cannot even list the project's volumes.
    _login(app, OTHER_USER)
    denied = await client.get(f"{PROJECTS_PATH}/{project.id}/volumes")
    assert denied.status_code == 404


async def test_delete_volume_detaches_chapters(
    client, app, project_service, chapter_service, volume_service, novel_session
):
    project = await project_service.create_project(user_id=USER, title="Novel")
    volume = await volume_service.create_volume(project.id, USER, title="Vol 1")
    chapter = await chapter_service.create_chapter(project.id, USER, title="C1", volume_id=volume.id)

    _login(app)
    response = await client.delete(f"{PROJECTS_PATH}/{project.id}/volumes/{volume.id}")
    assert response.status_code == 204

    await novel_session.refresh(chapter)
    assert chapter.volume_id is None
    assert chapter.gmt_deleted is None
    stored = await chapter_service.get_project_chapter(project.id, chapter.id, USER)
    assert stored.id == chapter.id


# --------------------------------------------------------------------------- #
# Chapters
# --------------------------------------------------------------------------- #
async def test_chapter_patch_moves_and_detaches_volume(
    client, app, project_service, chapter_service, volume_service, novel_session
):
    project = await project_service.create_project(user_id=USER, title="Novel")
    volume = await volume_service.create_volume(project.id, USER, title="Vol 1")
    chapter = await chapter_service.create_chapter(project.id, USER, title="C1")
    chapter_path = f"{PROJECTS_PATH}/{project.id}/chapters/{chapter.id}"

    _login(app)

    # Move into the volume.
    moved = await client.patch(chapter_path, json={"volume_id": volume.id, "title": "Renamed"})
    assert moved.status_code == 200
    assert moved.json()["volume_id"] == volume.id
    assert moved.json()["title"] == "Renamed"

    # An explicit null must really clear the relation (not be skipped).
    detached = await client.patch(chapter_path, json={"volume_id": None})
    assert detached.status_code == 200
    assert detached.json()["volume_id"] is None
    await novel_session.refresh(chapter)
    assert chapter.volume_id is None

    # A volume of another project is indistinguishable from a missing one.
    other = await project_service.create_project(user_id=USER, title="P2")
    foreign_volume = await volume_service.create_volume(other.id, USER, title="Other")
    rejected = await client.patch(chapter_path, json={"volume_id": foreign_volume.id})
    assert rejected.status_code == 404
    assert rejected.json()["error_code"] == "NOVEL_VOLUME_NOT_FOUND"

    # NOT NULL fields reject an explicit null instead of silently ignoring it.
    bad_title = await client.patch(chapter_path, json={"title": None})
    assert bad_title.status_code == 422


async def test_chapter_delete_keeps_revisions_and_retires_document(
    client, app, project_service, chapter_service, novel_session
):
    project = await project_service.create_project(user_id=USER, title="Novel")
    chapter = await chapter_service.create_chapter(project.id, USER, title="C1")
    other = await chapter_service.create_chapter(project.id, USER, title="C2")
    novel_session.add(
        ChapterRevision(
            chapter_id=chapter.id,
            revision_number=1,
            content_hash="0" * 64,
            content_format="markdown",
            word_count=1,
            source_type="MANUAL",
        )
    )
    # A mirror Document, as the body-save flow would have created it.
    document = Document(
        user=USER,
        name=f"chapter-{chapter.id}.md",
        status=DocumentStatus.PENDING,
        size=1,
        collection_id=project.collection_id,
        content_hash="0" * 64,
        object_path=f"novel/{project.id}/{chapter.id}/{'0' * 64}.md",
        doc_metadata="{}",
    )
    novel_session.add(document)
    await novel_session.flush()
    chapter.document_id = document.id
    await novel_session.flush()

    _login(app)
    response = await client.delete(f"{PROJECTS_PATH}/{project.id}/chapters/{chapter.id}")
    assert response.status_code == 204

    # The deleted chapter is gone from the API but its history is append-only.
    listed = await client.get(f"{PROJECTS_PATH}/{project.id}/chapters")
    assert [item["id"] for item in listed.json()["items"]] == [other.id]
    missing = await client.get(f"{PROJECTS_PATH}/{project.id}/chapters/{chapter.id}")
    assert missing.status_code == 404

    revisions = await novel_session.scalar(
        select(func.count(ChapterRevision.id)).where(ChapterRevision.chapter_id == chapter.id)
    )
    assert revisions == 1

    # The retrieval pointer is retired; the body object is deliberately kept.
    await novel_session.refresh(document)
    assert document.status == DocumentStatus.DELETED
    assert document.gmt_deleted is not None
    assert document.object_path is not None

    stored = await novel_session.get(NovelChapter, other.id)
    assert stored.gmt_deleted is None


async def test_chapter_reorder_is_project_scoped(client, app, project_service, chapter_service):
    project = await project_service.create_project(user_id=USER, title="Novel")
    other = await project_service.create_project(user_id=USER, title="P2")
    first = await chapter_service.create_chapter(project.id, USER, title="C1")
    second = await chapter_service.create_chapter(project.id, USER, title="C2")
    foreign = await chapter_service.create_chapter(other.id, USER, title="Other")

    _login(app)
    reordered = await client.post(
        f"{PROJECTS_PATH}/{project.id}/chapters/reorder",
        json={"ordered_ids": [second.id, first.id]},
    )
    assert reordered.status_code == 200
    listed = await client.get(f"{PROJECTS_PATH}/{project.id}/chapters")
    assert [item["id"] for item in listed.json()["items"]] == [second.id, first.id]

    # A chapter of another project is not part of the scope.
    cross_project = await client.post(
        f"{PROJECTS_PATH}/{project.id}/chapters/reorder",
        json={"ordered_ids": [second.id, foreign.id]},
    )
    assert cross_project.status_code == 400


# --------------------------------------------------------------------------- #
# NovelProject <-> Collection lifecycle
# --------------------------------------------------------------------------- #
async def test_project_creation_creates_dedicated_collection(project_service, novel_session):
    project = await project_service.create_project(user_id=USER, title="Novel")

    assert project.collection_id is not None
    collection = await novel_session.get(Collection, project.collection_id)
    assert collection is not None
    assert collection.user == USER
    assert collection.type == CollectionType.DOCUMENT
    assert collection.status == CollectionStatus.ACTIVE
    assert collection.gmt_deleted is None

    # A second project gets its own collection, never the first one.
    second = await project_service.create_project(user_id=USER, title="Novel 2")
    assert second.collection_id not in (None, project.collection_id)


async def test_initialize_collection_is_idempotent(client, app, project_service, novel_session):
    # A legacy project without a knowledge base.
    project = await project_service.create_project(user_id=USER, title="Legacy", with_dedicated_collection=False)
    assert project.collection_id is None

    _login(app)
    path = f"{PROJECTS_PATH}/{project.id}/collection"

    first = await client.post(path)
    assert first.status_code == 200
    assert first.json()["created"] is True
    collection_id = first.json()["collection_id"]
    assert collection_id is not None
    assert first.json()["project"]["collection_id"] == collection_id

    second = await client.post(path)
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["collection_id"] == collection_id

    total = await novel_session.scalar(
        select(func.count(Collection.id)).where(Collection.user == USER, Collection.status != CollectionStatus.DELETED)
    )
    assert total == 1

    # A foreign user can neither read nor initialize the project.
    _login(app, OTHER_USER)
    denied = await client.post(path)
    assert denied.status_code == 404


async def test_binding_an_already_used_collection_is_rejected(client, app, project_service):
    owner_project = await project_service.create_project(user_id=USER, title="Owner")
    legacy_project = await project_service.create_project(user_id=USER, title="Legacy", with_dedicated_collection=False)

    _login(app)
    response = await client.patch(
        f"{PROJECTS_PATH}/{legacy_project.id}",
        json={"collection_id": owner_project.collection_id},
    )

    assert response.status_code == 409
    assert response.json()["error_code"] == "NOVEL_COLLECTION_ALREADY_LINKED"
    stored = await project_service.get_project(legacy_project.id, USER)
    assert stored.collection_id is None


async def test_bind_existing_empty_collection(project_service, novel_session):
    legacy_project = await project_service.create_project(user_id=USER, title="Legacy", with_dedicated_collection=False)
    empty = Collection(
        title="Empty",
        user=USER,
        status=CollectionStatus.ACTIVE,
        type=CollectionType.DOCUMENT,
        config="{}",
    )
    novel_session.add(empty)
    await novel_session.flush()

    bound = await project_service.patch_project(legacy_project.id, USER, {"collection_id": empty.id})
    assert bound.collection_id == empty.id


async def test_delete_project_soft_deletes_its_collection(project_service, novel_session):
    project = await project_service.create_project(user_id=USER, title="Novel")
    collection_id = project.collection_id
    assert collection_id is not None

    await project_service.delete_project(project.id, USER)

    collection = await novel_session.get(Collection, collection_id)
    assert collection.status == CollectionStatus.DELETED
    assert collection.gmt_deleted is not None
