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

"""Metadata / DDL and constraint-enforcement tests for the novel knowledge
models (M2.2).

Two families of checks:

* Pure metadata / DDL assertions (no database): the nine knowledge tables are
  registered on ``Base.metadata``, primary-key prefixes / defaults, foreign
  keys, composite unique keys, partial unique indexes, CHECK constraints, and
  the migration's ``upgrade`` / ``downgrade`` object scope.
* Constraint-enforcement tests against the in-memory SQLite database provided
  by the ``novel_session`` fixture: partial unique indexes, soft-delete
  re-creation and CHECK constraints actually reject invalid rows. SQLite
  supports partial indexes and *named* CHECK constraints, and the models declare
  both ``postgresql_where`` and ``sqlite_where`` so the PostgreSQL and SQLite
  definitions are guaranteed to agree.

Specification source: ``docs/zh-CN/design/novel_knowledge_model_design.md``
(§3 fields, §4 foreign keys, §5 unique constraints / indexes, §11 migration).
"""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy import CheckConstraint, create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

import aperag
from aperag.db.models import Base
from aperag.novel import knowledge_models as km
from aperag.novel import models as novel_models
from aperag.utils.utils import utc_now

KNOWLEDGE_TABLE_NAMES = {
    "novel_entity",
    "novel_evidence",
    "novel_entity_alias",
    "novel_relationship",
    "novel_entity_evidence",
    "novel_entity_alias_evidence",
    "novel_relationship_evidence",
    "novel_entity_merge_log",
    "novel_knowledge_invalidation_job",
}

MIGRATION_REVISION = "e4f5a6b7c8d9"
MIGRATION_DOWN_REVISION = "d3e4f5a6b7c8"

ACTIVE_WHERE = "state = 'ACTIVE' AND gmt_deleted IS NULL"
SPAN_WHERE = "revision_id IS NOT NULL AND span_start IS NOT NULL AND span_end IS NOT NULL AND gmt_deleted IS NULL"
QUOTE_WHERE = "revision_id IS NOT NULL AND span_start IS NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
DOCUMENT_WHERE = "revision_id IS NULL AND document_id IS NOT NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
INVALIDATION_WHERE = "status IN ('PENDING','RUNNING','FAILED')"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _fk_targets(table):
    """Return the set of ``table.column`` foreign-key targets of a table."""
    return {fk.target_fullname for column in table.columns for fk in column.foreign_keys}


def _index(table, name):
    return next(i for i in table.indexes if i.name == name)


def _check_text(model_table, name):
    for constraint in model_table.constraints:
        if isinstance(constraint, CheckConstraint) and constraint.name == name:
            return str(constraint.sqltext)
    raise AssertionError(f"CHECK constraint {name} not found")


def _assert_partial_unique(table, name, columns, predicate):
    idx = _index(table, name)
    assert idx.unique is True
    assert [c.name for c in idx.columns] == columns
    pg_where = idx.dialect_options["postgresql"]["where"]
    sqlite_where = idx.dialect_options["sqlite"]["where"]
    assert pg_where is not None, f"{name} is missing postgresql_where"
    assert sqlite_where is not None, f"{name} is missing sqlite_where"
    # The two dialect predicates must be textually identical.
    assert str(pg_where) == str(sqlite_where) == predicate
    return idx


# --------------------------------------------------------------------------- #
# Registration / primary keys / defaults
# --------------------------------------------------------------------------- #
def test_knowledge_tables_registered():
    """1. The nine knowledge tables must be present in Base.metadata."""
    assert KNOWLEDGE_TABLE_NAMES.issubset(set(Base.metadata.tables.keys()))


def test_knowledge_pk_prefixes():
    """2. Primary keys follow the ``<prefix> + random_id()`` convention."""
    assert km.NovelEntity.__table__.c.id.default.arg(None).startswith("ne")
    assert km.NovelEntityAlias.__table__.c.id.default.arg(None).startswith("nea")
    assert km.NovelRelationship.__table__.c.id.default.arg(None).startswith("nrl")
    assert km.NovelEvidence.__table__.c.id.default.arg(None).startswith("nev")
    assert km.NovelEntityEvidence.__table__.c.id.default.arg(None).startswith("neev")
    assert km.NovelEntityAliasEvidence.__table__.c.id.default.arg(None).startswith("naev")
    assert km.NovelRelationshipEvidence.__table__.c.id.default.arg(None).startswith("nrev")
    assert km.NovelEntityMergeLog.__table__.c.id.default.arg(None).startswith("neml")
    assert km.NovelKnowledgeInvalidationJob.__table__.c.id.default.arg(None).startswith("nkij")


def test_knowledge_column_defaults():
    """2. Enum / scalar defaults are defined at the ORM layer."""
    entity = km.NovelEntity
    assert entity.review_status.default.arg == km.KnowledgeReviewStatus.CANDIDATE
    assert entity.assertion_kind.default.arg == km.AssertionKind.EXPLICIT
    assert entity.analysis_source.default.arg == km.AnalysisSource.AI_EXTRACTED
    assert entity.has_current_evidence.default.arg is False
    assert entity.row_version.default.arg == 1

    # JSON defaults must be callables so each row gets its own object.
    assert callable(entity.attributes.default.arg)
    assert entity.attributes.default.arg(None) == {}
    assert entity.attributes.default.arg(None) is not entity.attributes.default.arg(None)

    assert km.NovelRelationship.is_directed.default.arg is True
    assert km.NovelRelationship.narrative_from_key.default.arg == ""
    assert km.NovelRelationship.story_time_key.default.arg == ""

    evidence = km.NovelEvidence
    assert evidence.span_unit.default.arg == "char"
    assert evidence.evidence_type.default.arg == km.EvidenceType.NARRATION
    assert evidence.validity_status.default.arg == km.EvidenceValidityStatus.VALID

    job = km.NovelKnowledgeInvalidationJob
    assert job.status.default.arg == km.InvalidationJobStatus.PENDING
    assert job.attempt_count.default.arg == 0
    assert job.max_attempts.default.arg == 5


# --------------------------------------------------------------------------- #
# Foreign keys
# --------------------------------------------------------------------------- #
def test_evidence_real_foreign_keys():
    """3. Real FKs to project/chapter/revision; no polymorphic target columns."""
    targets = _fk_targets(km.NovelEvidence.__table__)
    assert "novel_project.id" in targets
    assert "novel_chapter.id" in targets
    assert "chapter_revision.id" in targets

    # The forbidden polymorphic design must not exist.
    assert "target_type" not in km.NovelEvidence.__table__.c
    assert "target_id" not in km.NovelEvidence.__table__.c

    constraints = {fc.name: fc for fc in km.NovelEvidence.__table__.foreign_key_constraints}
    assert constraints["fk_novel_evidence_revision"].ondelete == "RESTRICT"
    assert constraints["fk_novel_evidence_chapter"].ondelete == "CASCADE"
    assert constraints["fk_novel_evidence_project"].ondelete == "CASCADE"


def test_evidence_link_tables_dual_fk():
    """4. The three link tables FK both the knowledge table and novel_evidence."""
    for model, knowledge_target in (
        (km.NovelEntityEvidence, "novel_entity.id"),
        (km.NovelEntityAliasEvidence, "novel_entity_alias.id"),
        (km.NovelRelationshipEvidence, "novel_relationship.id"),
    ):
        targets = _fk_targets(model.__table__)
        assert knowledge_target in targets
        assert "novel_evidence.id" in targets


def test_self_reference_fks():
    """5. Self-referencing supersede/merge columns target their own tables."""
    assert "novel_entity.id" in _fk_targets(km.NovelEntity.__table__)  # merged_into_entity_id
    assert "novel_entity_alias.id" in _fk_targets(km.NovelEntityAlias.__table__)  # superseded_by_alias_id
    assert "novel_relationship.id" in _fk_targets(km.NovelRelationship.__table__)  # superseded_by_relationship_id


def test_composite_foreign_keys():
    """8. Composite FKs keep the child row inside the parent's scope."""
    relationship_fks = {fc.name: fc for fc in km.NovelRelationship.__table__.foreign_key_constraints}

    source = relationship_fks["fk_novel_relationship_source_entity"]
    assert [e.parent.name for e in source.elements] == ["source_entity_id", "project_id"]
    assert {e.column.table.name for e in source.elements} == {"novel_entity"}
    assert source.ondelete == "CASCADE"

    target = relationship_fks["fk_novel_relationship_target_entity"]
    assert [e.parent.name for e in target.elements] == ["target_entity_id", "project_id"]

    link_fks = {fc.name: fc for fc in km.NovelEntityEvidence.__table__.foreign_key_constraints}
    evidence_fk = link_fks["fk_novel_entity_evidence_evidence"]
    assert [e.parent.name for e in evidence_fk.elements] == ["evidence_id", "project_id"]
    assert {e.column.table.name for e in evidence_fk.elements} == {"novel_evidence"}


def test_cross_columns_are_not_polymorphic_anywhere():
    """No knowledge table uses a (target_type, target_id) polymorphic pattern."""
    for name in KNOWLEDGE_TABLE_NAMES:
        columns = Base.metadata.tables[name].c
        assert "target_type" not in columns
        assert "target_id" not in columns


# --------------------------------------------------------------------------- #
# Unique constraints / composite unique keys
# --------------------------------------------------------------------------- #
def test_composite_unique_keys():
    """7. ``(id, project_id)`` composite unique keys back the composite FKs."""
    for model in (km.NovelEntity, km.NovelEntityAlias, km.NovelRelationship, km.NovelEvidence):
        name = f"uq_{model.__tablename__}_id_project"
        constraint = next(c for c in model.__table__.constraints if c.name == name)
        assert [col.name for col in constraint.columns] == ["id", "project_id"]


def test_link_table_unique_constraints():
    """4. Each link table is unique per (target, evidence, link_type)."""
    for model, first_col in (
        (km.NovelEntityEvidence, "entity_id"),
        (km.NovelEntityAliasEvidence, "alias_id"),
        (km.NovelRelationshipEvidence, "relationship_id"),
    ):
        name = f"uq_{model.__tablename__}"
        constraint = next(c for c in model.__table__.constraints if c.name == name)
        assert [col.name for col in constraint.columns] == [first_col, "evidence_id", "link_type"]


# --------------------------------------------------------------------------- #
# CHECK constraints
# --------------------------------------------------------------------------- #
def test_check_constraints():
    """9. Evidence / relationship / entity CHECK constraints are defined."""
    evidence = km.NovelEvidence.__table__
    assert "chapter_id IS NOT NULL OR document_id IS NOT NULL" == _check_text(evidence, "ck_novel_evidence_target")
    assert "(span_start IS NULL) = (span_end IS NULL)" in _check_text(evidence, "ck_novel_evidence_span")
    assert _check_text(evidence, "ck_novel_evidence_span_requires_revision") == (
        "span_start IS NULL OR revision_id IS NOT NULL"
    )
    assert _check_text(evidence, "ck_novel_evidence_versionless_requires_document") == (
        "revision_id IS NOT NULL OR document_id IS NOT NULL"
    )
    assert _check_text(evidence, "ck_novel_evidence_anchor") == ("span_start IS NOT NULL OR quote_hash IS NOT NULL")

    assert _check_text(km.NovelRelationship.__table__, "ck_novel_relationship_endpoints") == (
        "source_entity_id <> target_entity_id"
    )

    entity = km.NovelEntity.__table__
    assert "(first_appearance_revision_id IS NULL) = (first_appearance_chapter_id IS NULL)" == _check_text(
        entity, "ck_novel_entity_first_appearance_pair"
    )
    assert "(last_appearance_revision_id IS NULL) = (last_appearance_chapter_id IS NULL)" == _check_text(
        entity, "ck_novel_entity_last_appearance_pair"
    )


def test_merge_log_fk_columns_not_null():
    """10. Merge log source/target entity columns are NOT NULL."""
    columns = km.NovelEntityMergeLog.__table__.c
    assert columns.source_entity_id.nullable is False
    assert columns.target_entity_id.nullable is False

    constraints = {fc.name: fc for fc in km.NovelEntityMergeLog.__table__.foreign_key_constraints}
    assert [e.parent.name for e in constraints["fk_novel_entity_merge_log_source"].elements] == [
        "source_entity_id",
        "project_id",
    ]
    assert [e.parent.name for e in constraints["fk_novel_entity_merge_log_target"].elements] == [
        "target_entity_id",
        "project_id",
    ]
    assert constraints["fk_novel_entity_merge_log_source"].ondelete == "RESTRICT"
    assert constraints["fk_novel_entity_merge_log_target"].ondelete == "RESTRICT"


def test_evidence_stale_vs_invalidated_columns():
    """STALE and INVALIDATED bookkeeping stay in separate column groups."""
    columns = km.NovelEvidence.__table__.c
    for name in (
        "stale_reason",
        "stale_at",
        "invalidated_reason",
        "invalidated_at",
        "invalidated_by",
    ):
        assert name in columns
    assert "invalidation_reason" not in columns


# --------------------------------------------------------------------------- #
# Partial unique indexes
# --------------------------------------------------------------------------- #
def test_partial_unique_indexes():
    """6. Current-state partial unique indexes (columns + dialect predicates)."""
    _assert_partial_unique(
        km.NovelEntityAlias.__table__,
        "uq_novel_entity_alias_entity_text_active",
        ["entity_id", "normalized_alias", "alias_type"],
        ACTIVE_WHERE,
    )
    _assert_partial_unique(
        km.NovelRelationship.__table__,
        "uq_novel_relationship_assertion",
        ["project_id", "assertion_key"],
        ACTIVE_WHERE,
    )
    _assert_partial_unique(
        km.NovelKnowledgeInvalidationJob.__table__,
        "uq_novel_invalidation_job_active",
        ["chapter_id", "target_revision_id"],
        INVALIDATION_WHERE,
    )
    _assert_partial_unique(
        km.NovelEvidence.__table__,
        "uq_novel_evidence_natural_span",
        ["revision_id", "evidence_type", "span_start", "span_end"],
        SPAN_WHERE,
    )
    _assert_partial_unique(
        km.NovelEvidence.__table__,
        "uq_novel_evidence_natural_quote",
        ["revision_id", "evidence_type", "quote_hash"],
        QUOTE_WHERE,
    )
    _assert_partial_unique(
        km.NovelEvidence.__table__,
        "uq_novel_evidence_document_quote",
        ["document_id", "evidence_type", "quote_hash"],
        DOCUMENT_WHERE,
    )


def test_evidence_index_scope_keys():
    """6b. Document-level index keys on document_id; fingerprints are NOT NULL."""
    idx = _index(km.NovelEvidence.__table__, "uq_novel_evidence_document_quote")
    columns = [c.name for c in idx.columns]
    # revision_id must NOT be part of the scope key (it is NULL here).
    assert "revision_id" not in columns
    assert columns == ["document_id", "evidence_type", "quote_hash"]

    relationship = km.NovelRelationship.__table__.c
    assert relationship.assertion_key.nullable is False
    assert relationship.narrative_from_key.nullable is False
    assert relationship.story_time_key.nullable is False


def test_evidence_partial_index_predicates_are_exclusive():
    """6. The three evidence partial indexes are pairwise mutually exclusive."""
    span = str(
        _index(km.NovelEvidence.__table__, "uq_novel_evidence_natural_span").dialect_options["postgresql"]["where"]
    )
    quote = str(
        _index(km.NovelEvidence.__table__, "uq_novel_evidence_natural_quote").dialect_options["postgresql"]["where"]
    )
    document = str(
        _index(km.NovelEvidence.__table__, "uq_novel_evidence_document_quote").dialect_options["postgresql"]["where"]
    )

    # Category 1 vs 2 differ on span presence.
    assert "span_start IS NOT NULL" in span
    assert "span_start IS NULL" in quote
    # Categories 1/2 require a revision; category 3 forbids one.
    assert "revision_id IS NOT NULL" in span
    assert "revision_id IS NOT NULL" in quote
    assert "revision_id IS NULL" in document


# --------------------------------------------------------------------------- #
# Invalidation job model
# --------------------------------------------------------------------------- #
def test_invalidation_job_model():
    """11. Invalidation job fields, lease columns, FKs and indexes."""
    table = km.NovelKnowledgeInvalidationJob.__table__
    assert "gmt_deleted" not in table.c

    columns = table.c
    assert columns.target_revision_id.nullable is False
    assert columns.base_revision_id.nullable is True
    assert columns.lease_token.nullable is True
    assert columns.lease_expires_at.nullable is True
    assert columns.next_retry_at.nullable is True
    for name in ("attempt_count", "max_attempts", "last_error", "started_at", "finished_at"):
        assert name in columns

    constraints = {fc.name: fc for fc in table.foreign_key_constraints}
    base_revision = constraints["fk_novel_knowledge_invalidation_job_base_revision"]
    assert [e.parent.name for e in base_revision.elements] == ["base_revision_id", "chapter_id"]
    assert base_revision.ondelete == "RESTRICT"
    assert constraints["fk_novel_knowledge_invalidation_job_chapter"].ondelete == "CASCADE"

    index_names = {i.name for i in table.indexes}
    assert "idx_novel_invalidation_job_scan" in index_names
    assert "idx_novel_invalidation_job_lease" in index_names


def test_no_use_alter_needed():
    """10. The new tables use inline FKs, no deferred ``use_alter`` constraints."""
    for name in KNOWLEDGE_TABLE_NAMES:
        for constraint in Base.metadata.tables[name].foreign_key_constraints:
            assert constraint.use_alter is False


def test_ddl_compiles_for_postgres():
    for name in KNOWLEDGE_TABLE_NAMES:
        ddl = str(CreateTable(Base.metadata.tables[name]).compile(dialect=postgresql.dialect()))
        assert f"CREATE TABLE {name}" in ddl


def test_alembic_autogenerate_discovers_knowledge_tables():
    """Autogenerate must detect the nine knowledge tables as new tables."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        diff = compare_metadata(context, Base.metadata)

    added_tables = {entry[1].name for entry in diff if entry[0] == "add_table"}
    assert KNOWLEDGE_TABLE_NAMES.issubset(added_tables)


# --------------------------------------------------------------------------- #
# Migration upgrade / downgrade scope (offline render, never executes SQL)
# --------------------------------------------------------------------------- #
def _load_migration_module():
    versions_dir = Path(aperag.__file__).parent / "migration" / "versions"
    matches = sorted(versions_dir.glob(f"*-{MIGRATION_REVISION}.py"))
    assert len(matches) == 1, matches
    spec = importlib.util.spec_from_file_location("novel_knowledge_migration", matches[0])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _render_migration(module, func_name):
    """Render ``upgrade``/``downgrade`` to PostgreSQL SQL without connecting."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    buffer = io.StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={"as_sql": True, "output_buffer": buffer},
    )
    module.op = Operations(context)
    getattr(module, func_name)()
    return buffer.getvalue()


class _CapturingOperations:
    """Record the DDL objects a migration's ``upgrade``/``downgrade`` creates.

    The migration is executed against this stub instead of a database connection,
    so the test never touches a database: it only compares *declarations*.
    """

    def __init__(self):
        self.tables = {}
        self.indexes = {}
        self.added_unique_constraints = []

    def f(self, name):
        return name

    def create_table(self, name, *args, **kwargs):
        self.tables[name] = list(args)

    def create_index(self, index_name, table_name, columns, unique=False, **kwargs):
        self.indexes[(table_name, index_name)] = {
            "columns": list(columns),
            "unique": bool(unique),
            "postgresql_where": kwargs.get("postgresql_where"),
            "sqlite_where": kwargs.get("sqlite_where"),
        }

    def create_unique_constraint(self, name, table_name, columns, **kwargs):
        self.added_unique_constraints.append((table_name, name, list(columns)))

    # No-op DDL the knowledge migration does not need for this comparison.
    def add_column(self, *args, **kwargs):
        pass

    def drop_index(self, *args, **kwargs):
        pass

    def drop_table(self, *args, **kwargs):
        pass

    def drop_constraint(self, *args, **kwargs):
        pass


class _ColumnOnlyOperations(_CapturingOperations):
    """Records only the ``add_column`` calls of a later, additive migration.

    The M2.2 migration declares the base knowledge schema; every milestone after
    it may only *add* columns to those tables (never rebuild them), so the parity
    assertion has to include those additions. Running the later migrations on
    this stub keeps the comparison declaration-only: creating/dropping tables and
    indexes is ignored, a column addition is merged into the captured schema.
    """

    def __init__(self):
        super().__init__()
        self.added_columns = {}

    def create_table(self, name, *args, **kwargs):
        pass

    def create_index(self, *args, **kwargs):
        pass

    def create_unique_constraint(self, *args, **kwargs):
        pass

    def add_column(self, table_name, column, *args, **kwargs):
        self.added_columns.setdefault(table_name, []).append(column)


def _load_migration_chain(base_revision):
    """Load the linear migration chain that follows ``base_revision``, in order."""
    versions_dir = Path(aperag.__file__).parent / "migration" / "versions"
    modules = {}
    for path in sorted(versions_dir.glob("*.py")):
        if path.name == "__init__.py":
            continue
        spec = importlib.util.spec_from_file_location(f"novel_migration_{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules[getattr(module, "revision", None)] = module

    chain = []
    current = base_revision
    while True:
        children = [module for module in modules.values() if getattr(module, "down_revision", None) == current]
        assert len(children) <= 1, f"branching migrations after {current}"
        if not children:
            return chain
        chain.append(children[0])
        current = children[0].revision


def _capture_migration_schema():
    module = _load_migration_module()
    operations = _CapturingOperations()
    module.op = operations
    module.upgrade()

    # Merge the columns added by the later additive migrations (e.g. the M2.7.5a
    # invalidation-job strategy counters) so the parity check covers them too.
    for later in _load_migration_chain(MIGRATION_REVISION):
        stub = _ColumnOnlyOperations()
        later.op = stub
        later.upgrade()
        for table_name, columns in stub.added_columns.items():
            operations.tables.setdefault(table_name, []).extend(columns)
    return operations


def _constraint_columns(constraint):
    """Local column names of a (possibly not-yet-bound) constraint/table arg."""
    columns = [column.name for column in constraint.columns]
    if columns:
        return columns
    return list(getattr(constraint, "_pending_colargs", None) or [])


def _normalized(text):
    return " ".join(str(text).replace("\n", " ").split()).replace('"', "")


def _orm_foreign_keys(table):
    return {
        constraint.name: (
            [element.parent.name for element in constraint.elements],
            [str(element.target_fullname) for element in constraint.elements],
            constraint.ondelete,
        )
        for constraint in table.foreign_key_constraints
    }


def _migration_foreign_keys(args):
    return {
        item.name: (
            _constraint_columns(item),
            [str(element.target_fullname) for element in item.elements],
            item.ondelete,
        )
        for item in args
        if isinstance(item, sa.ForeignKeyConstraint)
    }


def test_migration_column_and_constraint_parity_with_orm():
    """6. The migration must declare exactly what the ORM models declare.

    Column names / types / nullability, primary keys, named UNIQUE and CHECK
    constraints, foreign keys (local columns, targets, ``ON DELETE``) and every
    index (columns, uniqueness, partial-index predicates) are compared one by
    one. Server-side defaults are deliberately out of scope: the migration adds
    PostgreSQL ``server_default`` values while the ORM supplies the equivalent
    values in Python (see the migration docstring), so only the DDL *shape* is
    asserted here.
    """
    operations = _capture_migration_schema()
    assert set(operations.tables) == KNOWLEDGE_TABLE_NAMES

    for table_name in sorted(KNOWLEDGE_TABLE_NAMES):
        orm_table = Base.metadata.tables[table_name]
        declared = operations.tables[table_name]
        orm_columns = {column.name: column for column in orm_table.columns}
        declared_columns = {item.name: item for item in declared if isinstance(item, sa.Column)}

        assert set(declared_columns) == set(orm_columns), f"{table_name}: column set differs"
        for name, declared_column in declared_columns.items():
            orm_column = orm_columns[name]
            assert str(declared_column.type).lower() == str(orm_column.type).lower(), f"{table_name}.{name}: type"
            assert declared_column.nullable == orm_column.nullable, f"{table_name}.{name}: nullable"

        declared_pk = next(
            (_constraint_columns(item) for item in declared if isinstance(item, sa.PrimaryKeyConstraint)), []
        )
        assert declared_pk == [column.name for column in orm_table.primary_key.columns], f"{table_name}: PK"

        declared_unique = {
            item.name: _constraint_columns(item) for item in declared if isinstance(item, sa.UniqueConstraint)
        }
        orm_unique = {
            constraint.name: [column.name for column in constraint.columns]
            for constraint in orm_table.constraints
            if isinstance(constraint, sa.UniqueConstraint)
        }
        assert declared_unique == orm_unique, f"{table_name}: UNIQUE constraints"

        declared_checks = {
            item.name: _normalized(item.sqltext) for item in declared if isinstance(item, sa.CheckConstraint)
        }
        orm_checks = {
            constraint.name: _normalized(constraint.sqltext)
            for constraint in orm_table.constraints
            if isinstance(constraint, sa.CheckConstraint)
        }
        assert declared_checks == orm_checks, f"{table_name}: CHECK constraints"

        assert _migration_foreign_keys(declared) == _orm_foreign_keys(orm_table), f"{table_name}: foreign keys"

        declared_indexes = {name: spec for (owner, name), spec in operations.indexes.items() if owner == table_name}
        orm_indexes = {
            index.name: {
                "columns": [column.name for column in index.columns],
                "unique": bool(index.unique),
                "postgresql_where": index.dialect_options["postgresql"].get("where"),
                "sqlite_where": index.dialect_options["sqlite"].get("where"),
            }
            for index in orm_table.indexes
        }
        assert set(declared_indexes) == set(orm_indexes), f"{table_name}: index names"
        for name, declared_index in declared_indexes.items():
            orm_index = orm_indexes[name]
            assert declared_index["columns"] == orm_index["columns"], f"{table_name}.{name}: index columns"
            assert declared_index["unique"] == orm_index["unique"], f"{table_name}.{name}: index uniqueness"
            assert _normalized(declared_index["postgresql_where"]) == _normalized(orm_index["postgresql_where"]), (
                f"{table_name}.{name}: postgresql_where"
            )
            assert _normalized(declared_index["sqlite_where"]) == _normalized(orm_index["sqlite_where"]), (
                f"{table_name}.{name}: sqlite_where"
            )

    # The two composite UNIQUE keys the migration adds to the M1 tables.
    assert operations.added_unique_constraints == [
        ("novel_chapter", "uq_novel_chapter_id_project", ["id", "project_id"]),
        ("chapter_revision", "uq_chapter_revision_id_chapter", ["id", "chapter_id"]),
    ]


def test_migration_revision_chain():
    """5. The new revision chains onto the confirmed head."""
    module = _load_migration_module()
    assert module.revision == MIGRATION_REVISION
    assert module.down_revision == MIGRATION_DOWN_REVISION


def test_migration_upgrade_creates_only_new_objects():
    upgrade_sql = _render_migration(_load_migration_module(), "upgrade")

    for name in KNOWLEDGE_TABLE_NAMES:
        assert f"CREATE TABLE {name} " in upgrade_sql

    for name in (
        "uq_novel_chapter_id_project",
        "uq_chapter_revision_id_chapter",
        "uq_novel_entity_alias_entity_text_active",
        "uq_novel_relationship_assertion",
        "uq_novel_evidence_natural_span",
        "uq_novel_evidence_natural_quote",
        "uq_novel_evidence_document_quote",
        "uq_novel_invalidation_job_active",
        "ck_novel_evidence_target",
        "ck_novel_evidence_span",
        "ck_novel_evidence_span_requires_revision",
        "ck_novel_evidence_versionless_requires_document",
        "ck_novel_evidence_anchor",
        "ck_novel_relationship_endpoints",
    ):
        assert name in upgrade_sql

    # M1 tables are only altered to add a unique constraint, never re-created.
    for m1_table in ("novel_project", "novel_volume", "novel_chapter", "chapter_revision", "novel_import_job"):
        assert f"CREATE TABLE {m1_table} " not in upgrade_sql


def test_migration_downgrade_drops_only_new_objects():
    """12. downgrade drops exactly the nine tables + the two M1 constraints."""
    downgrade_sql = _render_migration(_load_migration_module(), "downgrade")

    for name in KNOWLEDGE_TABLE_NAMES:
        assert f"DROP TABLE {name}" in downgrade_sql

    for m1_table in ("novel_project", "novel_volume", "novel_chapter", "chapter_revision", "novel_import_job"):
        assert f"DROP TABLE {m1_table}" not in downgrade_sql

    assert "uq_novel_chapter_id_project" in downgrade_sql
    assert "uq_chapter_revision_id_chapter" in downgrade_sql


# --------------------------------------------------------------------------- #
# Constraint enforcement (SQLite via the novel_session fixture)
# --------------------------------------------------------------------------- #
async def _add(session, obj):
    session.add(obj)
    await session.flush()
    return obj


@pytest_asyncio.fixture
async def knowledge_fk_parents(novel_session):
    """Seed real parent rows so constraint tests run with SQLite FKs enabled."""
    novel_session.add(novel_models.NovelProject(id="np1", user_id="user1", title="Test project"))
    await novel_session.flush()

    novel_session.add_all(
        [
            km.NovelEntity(
                id=entity_id,
                project_id="np1",
                entity_type=km.NovelEntityType.CHARACTER,
                name=entity_id,
                normalized_name=entity_id,
            )
            for entity_id in ("ne1", "ne2", "ne3", "ne4")
        ]
    )
    novel_session.add(
        novel_models.NovelChapter(
            id="nc1",
            project_id="np1",
            chapter_number=1,
            title="Test chapter",
        )
    )
    await novel_session.flush()

    novel_session.add(
        novel_models.ChapterRevision(
            id="cr1",
            chapter_id="nc1",
            revision_number=1,
            content_hash="a" * 64,
            source_type=novel_models.RevisionSourceType.MANUAL,
        )
    )
    await novel_session.flush()

    novel_session.add(
        km.NovelEvidence(
            id="nev1",
            project_id="np1",
            chapter_id="nc1",
            revision_id="cr1",
            span_start=0,
            span_end=1,
            analysis_source=km.AnalysisSource.HUMAN_MANUAL,
        )
    )
    await novel_session.flush()


def _alias(**overrides):
    values = dict(
        project_id="np1",
        entity_id="ne1",
        alias_type=km.EntityAliasType.ALIAS,
        alias_text="Hero",
        normalized_alias="hero",
    )
    values.update(overrides)
    return km.NovelEntityAlias(**values)


def _relationship(**overrides):
    values = dict(
        project_id="np1",
        relationship_type="ALLY",
        source_entity_id="ne1",
        target_entity_id="ne2",
        assertion_key="a" * 64,
    )
    values.update(overrides)
    return km.NovelRelationship(**values)


def _evidence(**overrides):
    values = dict(project_id="np1", analysis_source=km.AnalysisSource.HUMAN_MANUAL)
    values.update(overrides)
    return km.NovelEvidence(**values)


async def test_alias_active_duplicate_is_rejected(novel_session, knowledge_fk_parents):
    """6. Two ACTIVE aliases with the same key violate the partial unique index."""
    await _add(novel_session, _alias())
    novel_session.add(_alias())
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_alias_superseded_allows_new_active(novel_session, knowledge_fk_parents):
    """6. A SUPERSEDED history row does not block a new ACTIVE row."""
    first = await _add(novel_session, _alias())
    first.state = km.AssertionState.SUPERSEDED
    await novel_session.flush()

    second = await _add(novel_session, _alias(entity_id="ne1"))
    assert second.state == km.AssertionState.ACTIVE
    assert first.state == km.AssertionState.SUPERSEDED


async def test_alias_soft_delete_allows_recreate(novel_session, knowledge_fk_parents):
    """5. After a soft delete the same key can be created again."""
    first = await _add(novel_session, _alias())
    first.gmt_deleted = utc_now()
    await novel_session.flush()

    second = await _add(novel_session, _alias())
    assert second.gmt_deleted is None


async def test_relationship_assertion_key_is_unique_when_active(novel_session, knowledge_fk_parents):
    """7. The ACTIVE assertion_key is a DB-level idempotency key."""
    await _add(novel_session, _relationship())
    novel_session.add(_relationship(source_entity_id="ne3", target_entity_id="ne4"))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_relationship_assertion_key_free_after_supersede(novel_session, knowledge_fk_parents):
    """7. A superseded assertion releases the key for a fresh ACTIVE row."""
    first = await _add(novel_session, _relationship())
    first.state = km.AssertionState.SUPERSEDED
    await novel_session.flush()

    await _add(novel_session, _relationship(source_entity_id="ne3", target_entity_id="ne4"))


async def test_evidence_document_level_partial_unique(novel_session, knowledge_fk_parents):
    """8. Document-level evidence is deduplicated by (document_id, type, hash)."""
    await _add(
        novel_session,
        _evidence(document_id="doc1", quote_hash="h1" * 32),
    )
    novel_session.add(_evidence(document_id="doc1", quote_hash="h1" * 32))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_evidence_span_level_partial_unique(novel_session, knowledge_fk_parents):
    """8. Span-level evidence is deduplicated by (revision, type, span)."""
    await _add(
        novel_session,
        _evidence(chapter_id="nc1", revision_id="cr1", span_start=0, span_end=5),
    )
    novel_session.add(_evidence(chapter_id="nc1", revision_id="cr1", span_start=0, span_end=5))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_evidence_quote_level_partial_unique(novel_session, knowledge_fk_parents):
    """8. Revision+quote-hash evidence is deduplicated by (revision, type, hash)."""
    await _add(
        novel_session,
        _evidence(chapter_id="nc1", revision_id="cr1", quote_hash="q" * 64),
    )
    novel_session.add(_evidence(chapter_id="nc1", revision_id="cr1", quote_hash="q" * 64))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_evidence_different_hash_coexists(novel_session, knowledge_fk_parents):
    """8. A different quote_hash is a different evidence row (indexes don't overreach)."""
    await _add(novel_session, _evidence(document_id="doc1", quote_hash="h1" * 32))
    other = await _add(novel_session, _evidence(document_id="doc1", quote_hash="h2" * 32))
    assert other.id is not None


async def test_evidence_check_span_order_enforced(novel_session, knowledge_fk_parents):
    """9. span_end < span_start violates ck_novel_evidence_span."""
    novel_session.add(_evidence(chapter_id="nc1", revision_id="cr1", span_start=10, span_end=3))
    with pytest.raises(IntegrityError, match="ck_novel_evidence_span"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_evidence_check_span_requires_revision(novel_session, knowledge_fk_parents):
    """9. A span without a revision violates ck_novel_evidence_span_requires_revision."""
    novel_session.add(_evidence(chapter_id="nc1", document_id="doc1", span_start=1, span_end=2))
    with pytest.raises(IntegrityError, match="ck_novel_evidence_span_requires_revision"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_evidence_check_requires_traceable_target(novel_session, knowledge_fk_parents):
    """9. Evidence with neither chapter nor document violates ck_novel_evidence_target."""
    novel_session.add(_evidence(revision_id="cr1", span_start=1, span_end=2))
    with pytest.raises(IntegrityError, match="ck_novel_evidence_target"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_evidence_check_requires_anchor(novel_session, knowledge_fk_parents):
    """9. Evidence with neither span nor quote_hash violates ck_novel_evidence_anchor."""
    novel_session.add(_evidence(document_id="doc1"))
    with pytest.raises(IntegrityError, match="ck_novel_evidence_anchor"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_entity_appearance_pair_check(novel_session, knowledge_fk_parents):
    """9. A revision without its chapter violates the appearance-pair CHECK."""
    novel_session.add(
        km.NovelEntity(
            project_id="np1",
            entity_type=km.NovelEntityType.CHARACTER,
            name="Hero",
            normalized_name="hero",
            first_appearance_revision_id="cr1",
        )
    )
    with pytest.raises(IntegrityError, match="ck_novel_entity_first_appearance_pair"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_link_table_duplicate_is_rejected(novel_session, knowledge_fk_parents):
    """4. The link-table unique constraint blocks duplicate links."""
    await _add(
        novel_session,
        km.NovelEntityEvidence(project_id="np1", entity_id="ne1", evidence_id="nev1"),
    )
    novel_session.add(km.NovelEntityEvidence(project_id="np1", entity_id="ne1", evidence_id="nev1"))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_invalidation_job_duplicate_active_is_rejected(novel_session, knowledge_fk_parents):
    """11. The active-only unique index blocks duplicate (chapter, target_revision)."""
    await _add(
        novel_session,
        km.NovelKnowledgeInvalidationJob(project_id="np1", chapter_id="nc1", target_revision_id="cr1"),
    )
    novel_session.add(km.NovelKnowledgeInvalidationJob(project_id="np1", chapter_id="nc1", target_revision_id="cr1"))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        await novel_session.flush()
    await novel_session.rollback()


async def test_invalidation_job_done_allows_reenqueue(novel_session, knowledge_fk_parents):
    """11. A DONE job leaves the active partial index, so re-enqueue is allowed."""
    job = await _add(
        novel_session,
        km.NovelKnowledgeInvalidationJob(project_id="np1", chapter_id="nc1", target_revision_id="cr1"),
    )
    job.status = km.InvalidationJobStatus.DONE
    await novel_session.flush()

    await _add(
        novel_session,
        km.NovelKnowledgeInvalidationJob(project_id="np1", chapter_id="nc1", target_revision_id="cr1"),
    )
