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

"""Shared fixtures for novel unit tests.

The novel tables are created in an in-memory SQLite database. Cross-module
references (user_id, collection_id, document_id) are application-level, not real
foreign keys, but the services do read a few core ApeRAG tables to enforce
ownership (``collection``) and quotas (``document``/``user_quota``), so those are
created too.

Every project now owns a dedicated Document Collection created in the same
transaction as the project, so ``max_collection_count`` has to exist for the
users the tests create projects for. Only that quota is seeded: the document
quotas stay absent on purpose, so the body/mirror-Document tests keep exercising
their explicit quota setup (and the sync-failure path) instead of inheriting a
permissive default.
"""

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from aperag.db.models import Base, UserQuota
from aperag.novel import knowledge_models as novel_knowledge_models  # noqa: F401  register knowledge tables
from aperag.novel import models as novel_models  # noqa: F401  register novel tables

NOVEL_TABLES = [
    "novel_project",
    "novel_volume",
    "novel_chapter",
    "chapter_revision",
    "novel_import_job",
    # Novel knowledge-domain tables (M2.2).
    "novel_entity",
    "novel_evidence",
    "novel_entity_alias",
    "novel_relationship",
    "novel_entity_evidence",
    "novel_entity_alias_evidence",
    "novel_relationship_evidence",
    "novel_entity_merge_log",
    "novel_knowledge_invalidation_job",
    # Novel knowledge run management / review audit (M2.7.2).
    "novel_knowledge_extraction_run",
    "novel_knowledge_review_log",
    # Core ApeRAG tables the novel services consult for ownership/quotas.
    "collection",
    "document",
    "document_index",
    "user_quota",
]


@pytest.fixture(autouse=True)
def _no_collection_task_dispatch(monkeypatch):
    """Never publish collection / invalidation tasks from the novel unit tests.

    Creating a project also queues the physical initialization of its dedicated
    collection; that is a post-commit fire-and-forget side effect, so the unit
    tests replace the dispatch instead of hitting a broker that does not exist
    here (and waiting for its connection retries). Saving a chapter body queues a
    knowledge-invalidation job for the same reason (M2.7.5a); the job row itself
    is still written in the test database, only the Celery publish is replaced.
    """
    monkeypatch.setattr(
        "aperag.service.novel_project_service._dispatch_collection_initialization",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "aperag.service.novel_project_service._dispatch_collection_cleanup",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "aperag.service.chapter_revision_service.dispatch_invalidation_job",
        lambda job_id: None,
    )
    monkeypatch.setattr(
        "aperag.service.novel_knowledge_invalidation_service.dispatch_invalidation_job",
        lambda job_id: None,
    )
    monkeypatch.setattr(
        "aperag.service.novel_knowledge_extraction_run_service._dispatch_extraction_run",
        lambda run_id: None,
    )


@pytest_asyncio.fixture
async def novel_engine():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    event.listen(
        engine.sync_engine,
        "connect",
        lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"),
    )
    tables = [Base.metadata.tables[name] for name in NOVEL_TABLES]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables))
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def novel_session(novel_engine):
    async with AsyncSession(novel_engine, expire_on_commit=False) as session:
        try:
            for user_id in ("user1", "user2"):
                session.add(UserQuota(user=user_id, key="max_collection_count", quota_limit=100, current_usage=0))
            await session.flush()
            yield session
        finally:
            await session.rollback()
