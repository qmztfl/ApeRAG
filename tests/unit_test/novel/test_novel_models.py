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

"""Basic model tests for the novel module (M1.1).

These tests are purely metadata / DDL level and never touch a real database.
"""

from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import AddConstraint, CreateTable

from aperag.db.models import Base
from aperag.novel.models import (
    ChapterRevision,
    NovelChapter,
    NovelImportJob,
    NovelProject,
    NovelVolume,
)

NOVEL_TABLE_NAMES = {
    "novel_project",
    "novel_volume",
    "novel_chapter",
    "chapter_revision",
    "novel_import_job",
}


def _fk_targets(table):
    return {fk.target_fullname for column in table.columns for fk in column.foreign_keys}


def test_tables_registered_in_metadata():
    """All five novel tables must be present in Base.metadata."""
    assert NOVEL_TABLE_NAMES.issubset(set(Base.metadata.tables.keys()))


def test_primary_key_prefixes():
    """Primary keys follow the ApeRAG ``<prefix> + random_id()`` convention."""
    # SQLAlchemy wraps zero-argument callables into a context-aware default.
    assert NovelProject.__table__.c.id.default.arg(None).startswith("np")
    assert NovelVolume.__table__.c.id.default.arg(None).startswith("nv")
    assert NovelChapter.__table__.c.id.default.arg(None).startswith("nc")
    assert ChapterRevision.__table__.c.id.default.arg(None).startswith("cr")
    assert NovelImportJob.__table__.c.id.default.arg(None).startswith("nij")


def test_intra_module_foreign_keys():
    """Intra-module relations are backed by real database foreign keys."""
    assert "novel_project.id" in _fk_targets(NovelVolume.__table__)
    assert "novel_project.id" in _fk_targets(NovelImportJob.__table__)

    assert {"novel_project.id", "novel_volume.id", "chapter_revision.id"} <= _fk_targets(NovelChapter.__table__)
    assert {"novel_chapter.id", "novel_import_job.id", "chapter_revision.id"} <= _fk_targets(ChapterRevision.__table__)


def test_cross_module_references_have_no_foreign_key():
    """user_id / collection_id / document_id are app-layer, without DB FKs."""
    fk_targets = _fk_targets(NovelProject.__table__) | _fk_targets(NovelChapter.__table__)
    assert "user.id" not in fk_targets
    assert "collection.id" not in fk_targets
    assert "document.id" not in fk_targets


def test_circular_fk_is_deferred_with_use_alter():
    """Chapter.current_revision_id <-> ChapterRevision.chapter_id is circular."""
    constraints = {c.name: c for c in NovelChapter.__table__.foreign_key_constraints}
    assert "fk_novel_chapter_current_revision" in constraints
    assert constraints["fk_novel_chapter_current_revision"].use_alter is True

    # Deferred FKs are emitted as a separate ALTER TABLE ... ADD CONSTRAINT.
    alter_sql = str(
        AddConstraint(constraints["fk_novel_chapter_current_revision"]).compile(dialect=postgresql.dialect())
    )
    assert "ALTER TABLE novel_chapter" in alter_sql
    assert "FOREIGN KEY(current_revision_id)" in alter_sql


def test_chapter_number_partial_unique_index():
    """Active-only uniqueness for chapter_number within a project."""
    idx = next(i for i in NovelChapter.__table__.indexes if i.name == "uq_novel_chapter_project_number_active")
    assert idx.unique is True
    assert [c.name for c in idx.columns] == ["project_id", "chapter_number"]
    assert "gmt_deleted IS NULL" in str(idx.dialect_options["postgresql"]["where"])


def test_revision_number_unique_constraint():
    """Revision numbers must be unique per chapter."""
    names = {c.name for c in ChapterRevision.__table__.constraints}
    assert "uq_chapter_revision_chapter_number" in names


def test_volume_number_unique_constraint():
    names = {c.name for c in NovelVolume.__table__.constraints}
    assert "uq_novel_volume_project_number" in names


def test_project_collection_unique_constraint():
    names = {c.name for c in NovelProject.__table__.constraints}
    assert "uq_novel_project_collection" in names


def test_ddl_compiles_for_postgres():
    """All five tables compile to valid PostgreSQL DDL."""
    for name in NOVEL_TABLE_NAMES:
        table = Base.metadata.tables[name]
        ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        assert f"CREATE TABLE {name}" in ddl


def test_alembic_autogenerate_discovers_novel_tables():
    """Autogenerate must detect the five novel tables as new tables.

    Uses a throwaway in-memory SQLite connection so the real database is never
    touched.
    """
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        diff = compare_metadata(context, Base.metadata)

    added_tables = {entry[1].name for entry in diff if entry[0] == "add_table"}
    assert NOVEL_TABLE_NAMES.issubset(added_tables)
