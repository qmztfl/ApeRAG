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

"""Fixtures for novel PostgreSQL integration tests.

These tests exercise behaviour that SQLite cannot emulate (partial unique
indexes, ``SELECT ... FOR UPDATE`` row locks, ``NULL`` distinctness in unique
constraints). They use the PostgreSQL instance configured through
``DATABASE_URL`` (falling back to the ``POSTGRES_*`` settings). When the
database is not configured or unreachable the tests are skipped instead of
failing, so they are safe to keep in the default test tree.
"""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from aperag.config import async_engine as global_async_engine
from aperag.config import get_async_database_url, settings
from aperag.db.models import Base, Collection, CollectionStatus, CollectionType, UserQuota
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
]


async def _ensure_novel_columns(engine, table_names):
    """Reconcile the novel tables with the current models (add missing columns).

    ``create_all(checkfirst=True)`` only creates *missing tables*; it never
    alters an existing one. Because the local integration database may hold the
    novel tables from an earlier revision of the module, new model columns must
    be added explicitly. This mirrors the migration but stays non-destructive and
    idempotent (``ADD COLUMN IF NOT EXISTS``, new columns are nullable so existing
    rows are unaffected), so the integration suite keeps running without applying
    Alembic revisions.
    """
    async with engine.begin() as conn:

        def _sync(sync_conn):
            inspector = inspect(sync_conn)
            for name in table_names:
                existing = {column["name"] for column in inspector.get_columns(name)}
                for column in Base.metadata.tables[name].columns:
                    if column.name in existing:
                        continue
                    column_type = column.type.compile(dialect=sync_conn.dialect)
                    sync_conn.execute(
                        text(f'ALTER TABLE {name} ADD COLUMN IF NOT EXISTS "{column.name}" {column_type}')
                    )

        await conn.run_sync(_sync)


@pytest.fixture(autouse=True)
def _no_index_trigger(monkeypatch):
    """Keep the integration tests hermetic: never publish to the Celery broker."""
    monkeypatch.setattr(
        "aperag.service.chapter_document_sync_service._trigger_index_reconciliation",
        lambda: None,
    )


@pytest_asyncio.fixture(autouse=True)
async def _dispose_global_engine():
    """Dispose the module-level engine inside the test's event loop.

    The session-less services talk to the process-wide ``async_engine``. Each
    test runs on its own event loop, so any connection left in that pool would
    be reused on a closed loop (asyncpg raises ``Event loop is closed``).
    """
    yield
    await global_async_engine.dispose()


@pytest_asyncio.fixture
async def pg_engine():
    """A connected async engine with the novel tables guaranteed to exist."""
    url = settings.database_url
    if not url:
        pytest.skip("DATABASE_URL is not configured; skipping novel PostgreSQL integration tests")

    engine = create_async_engine(get_async_database_url(url), pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - environment dependent
        await engine.dispose()
        pytest.skip(f"PostgreSQL is not reachable: {exc}")

    tables = [Base.metadata.tables[name] for name in NOVEL_TABLES]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables, checkfirst=True))
    await _ensure_novel_columns(engine, NOVEL_TABLES)

    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def pg_user(pg_engine):
    """A unique owner id; every row it creates is removed on teardown.

    Deleting the project cascades to volumes, chapters, revisions and import
    jobs (see the ``ondelete="CASCADE"`` foreign keys).
    """
    user_id = "itest-" + uuid.uuid4().hex[:12]
    yield user_id
    async with pg_engine.begin() as conn:
        await conn.execute(text("DELETE FROM novel_project WHERE user_id = :uid"), {"uid": user_id})


@pytest_asyncio.fixture
async def pg_collection(pg_engine, pg_user):
    """A dedicated collection for a project, with its documents cleaned up.

    The novel module mirrors chapter bodies into core ``document`` rows, so the
    fixture also removes any documents (and their ``document_index`` rows) it
    caused before dropping the collection itself.
    """
    async with AsyncSession(pg_engine, expire_on_commit=False) as session:
        collection = Collection(
            title="Novel Integration",
            user=pg_user,
            status=CollectionStatus.ACTIVE,
            type=CollectionType.DOCUMENT,
            config="{}",
        )
        session.add(collection)
        # Mirroring a chapter body creates a core ``document`` row, which routes
        # through the regular upload quota check and therefore needs quota rows.
        for key in ("max_document_count", "max_document_count_per_collection"):
            session.add(UserQuota(user=pg_user, key=key, quota_limit=10_000, current_usage=0))
        await session.commit()
        collection_id = collection.id

    yield collection_id

    async with pg_engine.begin() as conn:
        await conn.execute(
            text(
                "DELETE FROM document_index WHERE document_id IN (SELECT id FROM document WHERE collection_id = :cid)"
            ),
            {"cid": collection_id},
        )
        await conn.execute(text("DELETE FROM document WHERE collection_id = :cid"), {"cid": collection_id})
        await conn.execute(text("DELETE FROM collection WHERE id = :cid"), {"cid": collection_id})
        await conn.execute(text('DELETE FROM user_quota WHERE "user" = :uid'), {"uid": pg_user})
