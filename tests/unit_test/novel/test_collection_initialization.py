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

"""Tests for the M2.6.4 collection initialization hardening (one file, risky paths).

Covered here:

- the Qdrant connector never re-creates an existing collection and tolerates a
  concurrent creation;
- ``CollectionTask.initialize_collection`` only creates the missing physical
  pieces, is a no-op when everything exists, and touches nothing when the state
  cannot be determined;
- the dedicated collection of a novel project disables the knowledge graph
  without changing the global defaults, a manually bound collection keeps its
  own config, and a repeated initialization re-dispatches the (idempotent) task
  instead of creating a second collection.

The vector/fulltext stores themselves are replaced by recorders: only the
decisions taken around them are under test here.
"""

import httpx
import pytest
from qdrant_client.http.exceptions import UnexpectedResponse

from aperag.db.models import Collection, CollectionStatus, CollectionType
from aperag.schema.utils import parseCollectionConfig
from aperag.schema.view_models import CollectionConfig
from aperag.service.novel_project_service import NovelProjectService
from aperag.tasks.collection import collection_task
from aperag.vectorstore.qdrant_connector import QdrantVectorStoreConnector

USER = "user1"


# --------------------------------------------------------------------------- #
# Vector store connector
# --------------------------------------------------------------------------- #
class _FakeQdrantClient:
    """Minimal store stand-in recording what the connector does to it."""

    def __init__(self, exists: bool = False, error: Exception = None):
        self.exists = exists
        self.error = error
        self.created = []
        self.recreated = []

    def collection_exists(self, collection_name: str) -> bool:
        return self.exists

    def create_collection(self, **kwargs):
        if self.error is not None:
            raise self.error
        self.created.append(kwargs)

    def recreate_collection(self, **kwargs):  # must never be reached
        self.recreated.append(kwargs)


def _connector(client) -> QdrantVectorStoreConnector:
    connector = object.__new__(QdrantVectorStoreConnector)
    connector.collection_name = "novel"
    connector.client = client
    return connector


def test_create_collection_leaves_an_existing_collection_untouched():
    client = _FakeQdrantClient(exists=True)

    _connector(client).create_collection(vector_size=8)

    assert client.created == []
    assert client.recreated == []


def test_create_collection_creates_only_a_missing_collection():
    client = _FakeQdrantClient(exists=False)

    _connector(client).create_collection(vector_size=8)

    assert len(client.created) == 1
    assert client.created[0]["vectors_config"].size == 8
    assert client.recreated == []


def test_create_collection_tolerates_a_concurrent_creation():
    conflict = UnexpectedResponse(
        status_code=409,
        reason_phrase="Conflict",
        content=b"",
        headers=httpx.Headers({}),
    )
    client = _FakeQdrantClient(exists=False, error=conflict)

    _connector(client).create_collection(vector_size=8)  # must not raise

    assert client.recreated == []


def test_vector_initialization_uses_the_non_destructive_create(monkeypatch):
    calls = []

    class _Connector:
        def create_collection(self, **kwargs):
            calls.append(kwargs)

        def recreate_collection(self, **kwargs):  # pragma: no cover - must not happen
            raise AssertionError("an existing vector collection must never be re-created")

    class _Adaptor:
        connector = _Connector()

    monkeypatch.setattr("aperag.tasks.collection.get_vector_db_connector", lambda **kwargs: _Adaptor())
    monkeypatch.setattr("aperag.tasks.collection.get_collection_embedding_service_sync", lambda collection: (None, 16))

    collection_task._initialize_vector_databases("col-1", object())

    assert calls == [{"vector_size": 16}]


# --------------------------------------------------------------------------- #
# Initialization task
# --------------------------------------------------------------------------- #
class _FakeCollection:
    def __init__(self, collection_id: str = "col-1", status=CollectionStatus.ACTIVE):
        self.id = collection_id
        self.status = status


class _FakeDbOps:
    def __init__(self, collection):
        self.collection = collection
        self.updated = 0

    def query_collection_by_id(self, collection_id):
        return self.collection if collection_id == self.collection.id else None

    def update_collection(self, collection):
        self.updated += 1


def _patch_task_state(monkeypatch, *, vector, fulltext, created, db_ops):
    """Bind the task to a fake database and fake index probes."""
    monkeypatch.setattr("aperag.tasks.collection.db_ops", db_ops)
    monkeypatch.setattr(collection_task, "_vector_collection_exists", lambda collection_id: vector)
    monkeypatch.setattr("aperag.tasks.collection.index_exists", lambda name: fulltext)
    monkeypatch.setattr(
        collection_task, "_initialize_vector_databases", lambda collection_id, collection: created.append("vector")
    )
    monkeypatch.setattr(collection_task, "_initialize_fulltext_index", lambda collection_id: created.append("fulltext"))


def test_initialization_is_a_no_op_when_every_index_exists(monkeypatch):
    created = []
    db_ops = _FakeDbOps(_FakeCollection())
    _patch_task_state(monkeypatch, vector=True, fulltext=True, created=created, db_ops=db_ops)

    result = collection_task.initialize_collection("col-1", 0)

    assert result.success is True
    assert result.data["created"] == []
    assert created == []


def test_initialization_creates_only_the_missing_piece(monkeypatch):
    created = []
    db_ops = _FakeDbOps(_FakeCollection())
    _patch_task_state(monkeypatch, vector=True, fulltext=False, created=created, db_ops=db_ops)

    result = collection_task.initialize_collection("col-1", 0)

    assert result.success is True
    assert created == ["fulltext"]
    assert result.data["created"] == ["fulltext"]


def test_initialization_touches_nothing_when_the_state_is_unknown(monkeypatch):
    created = []
    db_ops = _FakeDbOps(_FakeCollection())

    def _boom(collection_id):
        raise RuntimeError("vector store unreachable")

    _patch_task_state(monkeypatch, vector=False, fulltext=False, created=created, db_ops=db_ops)
    monkeypatch.setattr(collection_task, "_vector_collection_exists", _boom)

    result = collection_task.initialize_collection("col-1", 0)

    assert result.success is False
    assert created == []
    assert db_ops.updated == 0


def test_initialization_skips_a_deleted_collection(monkeypatch):
    created = []
    db_ops = _FakeDbOps(_FakeCollection(status=CollectionStatus.DELETED))
    _patch_task_state(monkeypatch, vector=False, fulltext=False, created=created, db_ops=db_ops)

    result = collection_task.initialize_collection("col-1", 0)

    assert result.success is False
    assert created == []


# --------------------------------------------------------------------------- #
# Novel project dedicated collection config / recovery
# --------------------------------------------------------------------------- #
@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


async def test_dedicated_collection_disables_the_knowledge_graph(project_service, novel_session):
    project = await project_service.create_project(user_id=USER, title="Novel")
    collection = await novel_session.get(Collection, project.collection_id)
    config = parseCollectionConfig(collection.config)

    assert config.enable_knowledge_graph is False
    # Everything else keeps the global default behaviour.
    assert config.enable_vector is True
    assert config.enable_fulltext is True
    assert config.enable_summary is False
    # The global default itself is untouched: ordinary collections stay KG-on.
    assert CollectionConfig().enable_knowledge_graph is True


async def test_historical_project_initialization_uses_the_novel_config(project_service, novel_session):
    legacy = await project_service.create_project(user_id=USER, title="Legacy", with_dedicated_collection=False)
    assert legacy.collection_id is None

    bound, created = await project_service.initialize_project_collection(legacy.id, USER)

    assert created is True
    collection = await novel_session.get(Collection, bound.collection_id)
    assert parseCollectionConfig(collection.config).enable_knowledge_graph is False


async def test_binding_an_existing_collection_keeps_its_config(project_service, novel_session):
    legacy = await project_service.create_project(user_id=USER, title="Legacy", with_dedicated_collection=False)
    existing = Collection(
        title="Mine",
        user=USER,
        status=CollectionStatus.ACTIVE,
        type=CollectionType.DOCUMENT,
        config=CollectionConfig().model_dump_json(),
    )
    novel_session.add(existing)
    await novel_session.flush()
    config_before = existing.config

    bound = await project_service.patch_project(legacy.id, USER, {"collection_id": existing.id})
    await novel_session.refresh(existing)

    assert bound.collection_id == existing.id
    assert existing.config == config_before
    assert parseCollectionConfig(existing.config).enable_knowledge_graph is True


async def test_repeated_initialization_redispatches_without_a_second_collection(
    monkeypatch, project_service, novel_session
):
    dispatched = []
    monkeypatch.setattr(
        "aperag.service.novel_project_service._dispatch_collection_initialization",
        lambda collection_id, document_quota: dispatched.append(collection_id),
    )

    project = await project_service.create_project(user_id=USER, title="Novel")
    dispatched.clear()

    again, created = await project_service.initialize_project_collection(project.id, USER)

    assert created is False
    assert again.collection_id == project.collection_id
    # The recovery path re-queues the idempotent initialization of that collection.
    assert dispatched == [project.collection_id]
