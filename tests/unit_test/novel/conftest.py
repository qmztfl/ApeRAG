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
"""

import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from aperag.db.models import Base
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
    # Core ApeRAG tables the novel services consult for ownership/quotas.
    "collection",
    "document",
    "document_index",
    "user_quota",
]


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
            yield session
        finally:
            await session.rollback()
