"""add novel knowledge tables

Revision ID: e4f5a6b7c8d9
Revises: d3e4f5a6b7c8
Create Date: 2026-11-27 12:00:00.000000

M2.2: novel knowledge-domain schema.

Creates the nine knowledge tables defined in
``docs/zh-CN/design/novel_knowledge_model_design.md`` (§3 fields, §4 foreign
keys, §5 unique constraints / indexes, §11 migration plan) on top of the M1
novel tables, and adds the two composite UNIQUE constraints on the M1 tables
(``novel_chapter`` / ``chapter_revision``) that back the new composite foreign
keys (§4.1). No M1 column is added or modified and no M1 migration file is
touched.

Conventions reused from ``b1c2d3e4f5a6`` (the M1 core-tables migration):

- Enum columns are plain ``sa.String(length=50)`` columns (``EnumColumn``), so
  no PostgreSQL ``ENUM`` type is created.
- ``gmt_created`` / ``gmt_updated`` carry ``server_default=sa.text('NOW()')``;
  integer columns that the ORM gives a scalar default carry the matching
  ``server_default`` string. All other defaults (enums, booleans, strings) are
  supplied by the ORM at the Python layer, mirroring the M1 migrations.
- The three relationship fingerprint columns ``narrative_from_key`` /
  ``story_time_key`` / ``assertion_key`` are ``NOT NULL`` with
  ``server_default=''`` (§11) so rows remain insertable during backfill; the
  real value is computed by the service layer (not implemented in M2.2).

Partial unique indexes declare both ``postgresql_where`` and ``sqlite_where``
with textually identical predicates (§5/§11) so PostgreSQL production and the
SQLite test database behave the same way.

``upgrade`` only creates objects; ``downgrade`` only drops the objects created
here (the nine tables, their indexes and the two M1 composite unique keys) and
never touches M1 tables or their data.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e4f5a6b7c8d9"
down_revision: Union[str, None] = "d3e4f5a6b7c8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ------------------------------------------------------------------
    # Step 0: composite UNIQUE keys on the M1 tables.
    #
    # These back the composite foreign keys of the knowledge tables (§4.1).
    # ``id`` is already the primary key, so ``(id, ...)`` is trivially unique
    # and adding the constraint is side-effect free. Only a new constraint is
    # added: no M1 migration file or column is modified.
    # ------------------------------------------------------------------
    op.create_unique_constraint("uq_novel_chapter_id_project", "novel_chapter", ["id", "project_id"])
    op.create_unique_constraint("uq_chapter_revision_id_chapter", "chapter_revision", ["id", "chapter_id"])

    # ------------------------------------------------------------------
    # Step 1: novel_entity (§3.1)
    # ------------------------------------------------------------------
    op.create_table(
        "novel_entity",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("entity_type", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=512), nullable=False),
        sa.Column("normalized_name", sa.String(length=512), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("attributes", sa.JSON(), nullable=True),
        sa.Column("assertion_kind", sa.String(length=50), nullable=False),
        sa.Column("analysis_source", sa.String(length=50), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=3, scale=2), nullable=True),
        sa.Column("review_status", sa.String(length=50), nullable=False),
        sa.Column("reviewed_by", sa.String(length=24), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("first_appearance_chapter_id", sa.String(length=24), nullable=True),
        sa.Column("first_appearance_revision_id", sa.String(length=24), nullable=True),
        sa.Column("last_appearance_chapter_id", sa.String(length=24), nullable=True),
        sa.Column("last_appearance_revision_id", sa.String(length=24), nullable=True),
        sa.Column("merged_into_entity_id", sa.String(length=24), nullable=True),
        sa.Column("has_current_evidence", sa.Boolean(), nullable=False),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_updated", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_deleted", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_entity")),
        sa.UniqueConstraint("id", "project_id", name="uq_novel_entity_id_project"),
        sa.CheckConstraint(
            "(first_appearance_revision_id IS NULL) = (first_appearance_chapter_id IS NULL)",
            name="ck_novel_entity_first_appearance_pair",
        ),
        sa.CheckConstraint(
            "(last_appearance_revision_id IS NULL) = (last_appearance_chapter_id IS NULL)",
            name="ck_novel_entity_last_appearance_pair",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_entity_project", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["first_appearance_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_entity_first_appearance_chapter",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["first_appearance_revision_id", "first_appearance_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_entity_first_appearance_revision",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["last_appearance_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_entity_last_appearance_chapter",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["last_appearance_revision_id", "last_appearance_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_entity_last_appearance_revision",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["merged_into_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_merged_into",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(op.f("ix_novel_entity_project_id"), "novel_entity", ["project_id"], unique=False)
    op.create_index(op.f("ix_novel_entity_entity_type"), "novel_entity", ["entity_type"], unique=False)
    op.create_index(op.f("ix_novel_entity_normalized_name"), "novel_entity", ["normalized_name"], unique=False)
    op.create_index(op.f("ix_novel_entity_review_status"), "novel_entity", ["review_status"], unique=False)
    op.create_index(
        op.f("ix_novel_entity_merged_into_entity_id"), "novel_entity", ["merged_into_entity_id"], unique=False
    )
    op.create_index(op.f("ix_novel_entity_gmt_deleted"), "novel_entity", ["gmt_deleted"], unique=False)
    op.create_index("idx_novel_entity_project_type", "novel_entity", ["project_id", "entity_type"], unique=False)
    op.create_index("idx_novel_entity_project_norm", "novel_entity", ["project_id", "normalized_name"], unique=False)
    op.create_index("idx_novel_entity_project_status", "novel_entity", ["project_id", "review_status"], unique=False)

    # ------------------------------------------------------------------
    # Step 2: novel_evidence (§3.4)
    # ------------------------------------------------------------------
    op.create_table(
        "novel_evidence",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("chapter_id", sa.String(length=24), nullable=True),
        sa.Column("revision_id", sa.String(length=24), nullable=True),
        sa.Column("document_id", sa.String(length=24), nullable=True),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column("quote_hash", sa.String(length=64), nullable=True),
        sa.Column("span_start", sa.Integer(), nullable=True),
        sa.Column("span_end", sa.Integer(), nullable=True),
        sa.Column("span_unit", sa.String(length=16), nullable=False),
        sa.Column("evidence_type", sa.String(length=50), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=3, scale=2), nullable=True),
        sa.Column("analysis_source", sa.String(length=50), nullable=False),
        sa.Column("analysis_run_id", sa.String(length=24), nullable=True),
        sa.Column("validity_status", sa.String(length=50), nullable=False),
        sa.Column("stale_reason", sa.Text(), nullable=True),
        sa.Column("stale_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_reason", sa.Text(), nullable=True),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_by", sa.String(length=24), nullable=True),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_updated", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_deleted", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_evidence")),
        sa.UniqueConstraint("id", "project_id", name="uq_novel_evidence_id_project"),
        sa.CheckConstraint("chapter_id IS NOT NULL OR document_id IS NOT NULL", name="ck_novel_evidence_target"),
        sa.CheckConstraint(
            "(span_start IS NULL) = (span_end IS NULL) AND (span_end IS NULL OR span_end >= span_start)",
            name="ck_novel_evidence_span",
        ),
        sa.CheckConstraint(
            "span_start IS NULL OR revision_id IS NOT NULL", name="ck_novel_evidence_span_requires_revision"
        ),
        sa.CheckConstraint(
            "revision_id IS NOT NULL OR document_id IS NOT NULL",
            name="ck_novel_evidence_versionless_requires_document",
        ),
        sa.CheckConstraint("span_start IS NOT NULL OR quote_hash IS NOT NULL", name="ck_novel_evidence_anchor"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_evidence_project", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_evidence_chapter",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"], ["chapter_revision.id"], name="fk_novel_evidence_revision", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["revision_id", "chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_evidence_revision_chapter",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(op.f("ix_novel_evidence_project_id"), "novel_evidence", ["project_id"], unique=False)
    op.create_index(op.f("ix_novel_evidence_chapter_id"), "novel_evidence", ["chapter_id"], unique=False)
    op.create_index(op.f("ix_novel_evidence_document_id"), "novel_evidence", ["document_id"], unique=False)
    op.create_index(op.f("ix_novel_evidence_quote_hash"), "novel_evidence", ["quote_hash"], unique=False)
    op.create_index(op.f("ix_novel_evidence_analysis_run_id"), "novel_evidence", ["analysis_run_id"], unique=False)
    op.create_index(op.f("ix_novel_evidence_validity_status"), "novel_evidence", ["validity_status"], unique=False)
    op.create_index(op.f("ix_novel_evidence_gmt_deleted"), "novel_evidence", ["gmt_deleted"], unique=False)
    op.create_index("idx_novel_evidence_project_chapter", "novel_evidence", ["project_id", "chapter_id"], unique=False)
    op.create_index("idx_novel_evidence_revision", "novel_evidence", ["revision_id"], unique=False)
    op.create_index(
        "idx_novel_evidence_project_validity", "novel_evidence", ["project_id", "validity_status"], unique=False
    )
    op.create_index("idx_novel_evidence_quote_hash", "novel_evidence", ["project_id", "quote_hash"], unique=False)
    # Category 1: revision + span.
    op.create_index(
        "uq_novel_evidence_natural_span",
        "novel_evidence",
        ["revision_id", "evidence_type", "span_start", "span_end"],
        unique=True,
        postgresql_where=sa.text(
            "revision_id IS NOT NULL AND span_start IS NOT NULL AND span_end IS NOT NULL AND gmt_deleted IS NULL"
        ),
        sqlite_where=sa.text(
            "revision_id IS NOT NULL AND span_start IS NOT NULL AND span_end IS NOT NULL AND gmt_deleted IS NULL"
        ),
    )
    # Category 2: revision + quote hash (no span).
    op.create_index(
        "uq_novel_evidence_natural_quote",
        "novel_evidence",
        ["revision_id", "evidence_type", "quote_hash"],
        unique=True,
        postgresql_where=sa.text(
            "revision_id IS NOT NULL AND span_start IS NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
        ),
        sqlite_where=sa.text(
            "revision_id IS NOT NULL AND span_start IS NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
        ),
    )
    # Category 3: document-level (no revision). Scope key is document_id, NOT revision_id.
    op.create_index(
        "uq_novel_evidence_document_quote",
        "novel_evidence",
        ["document_id", "evidence_type", "quote_hash"],
        unique=True,
        postgresql_where=sa.text(
            "revision_id IS NULL AND document_id IS NOT NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
        ),
        sqlite_where=sa.text(
            "revision_id IS NULL AND document_id IS NOT NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
        ),
    )

    # ------------------------------------------------------------------
    # Step 3: novel_entity_alias (§3.2)
    # ------------------------------------------------------------------
    op.create_table(
        "novel_entity_alias",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("entity_id", sa.String(length=24), nullable=False),
        sa.Column("alias_type", sa.String(length=50), nullable=False),
        sa.Column("alias_text", sa.String(length=512), nullable=False),
        sa.Column("normalized_alias", sa.String(length=512), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("context_hint", sa.Text(), nullable=True),
        sa.Column("assertion_kind", sa.String(length=50), nullable=False),
        sa.Column("analysis_source", sa.String(length=50), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=3, scale=2), nullable=True),
        sa.Column("review_status", sa.String(length=50), nullable=False),
        sa.Column("state", sa.String(length=50), nullable=False),
        sa.Column("narrative_from_chapter_id", sa.String(length=24), nullable=True),
        sa.Column("narrative_from_revision_id", sa.String(length=24), nullable=True),
        sa.Column("narrative_to_chapter_id", sa.String(length=24), nullable=True),
        sa.Column("narrative_to_revision_id", sa.String(length=24), nullable=True),
        sa.Column("story_time_start", sa.String(length=255), nullable=True),
        sa.Column("story_time_end", sa.String(length=255), nullable=True),
        sa.Column("superseded_by_alias_id", sa.String(length=24), nullable=True),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_updated", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_deleted", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_entity_alias")),
        sa.UniqueConstraint("id", "project_id", name="uq_novel_entity_alias_id_project"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_entity_alias_project", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_alias_entity",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["narrative_from_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_entity_alias_narrative_from_chapter",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["narrative_from_revision_id", "narrative_from_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_entity_alias_narrative_from_revision",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["narrative_to_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_entity_alias_narrative_to_chapter",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["narrative_to_revision_id", "narrative_to_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_entity_alias_narrative_to_revision",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by_alias_id", "project_id"],
            ["novel_entity_alias.id", "novel_entity_alias.project_id"],
            name="fk_novel_entity_alias_superseded_by",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(op.f("ix_novel_entity_alias_project_id"), "novel_entity_alias", ["project_id"], unique=False)
    op.create_index(
        op.f("ix_novel_entity_alias_normalized_alias"), "novel_entity_alias", ["normalized_alias"], unique=False
    )
    op.create_index(
        op.f("ix_novel_entity_alias_review_status"), "novel_entity_alias", ["review_status"], unique=False
    )
    op.create_index(op.f("ix_novel_entity_alias_state"), "novel_entity_alias", ["state"], unique=False)
    op.create_index(
        op.f("ix_novel_entity_alias_superseded_by_alias_id"),
        "novel_entity_alias",
        ["superseded_by_alias_id"],
        unique=False,
    )
    op.create_index(op.f("ix_novel_entity_alias_gmt_deleted"), "novel_entity_alias", ["gmt_deleted"], unique=False)
    op.create_index(
        "idx_novel_entity_alias_project_norm", "novel_entity_alias", ["project_id", "normalized_alias"], unique=False
    )
    op.create_index("idx_novel_entity_alias_entity", "novel_entity_alias", ["entity_id"], unique=False)
    # Only current (ACTIVE, non-deleted) aliases are unique; SUPERSEDED history is kept (§5).
    op.create_index(
        "uq_novel_entity_alias_entity_text_active",
        "novel_entity_alias",
        ["entity_id", "normalized_alias", "alias_type"],
        unique=True,
        postgresql_where=sa.text("state = 'ACTIVE' AND gmt_deleted IS NULL"),
        sqlite_where=sa.text("state = 'ACTIVE' AND gmt_deleted IS NULL"),
    )

    # ------------------------------------------------------------------
    # Step 4: novel_relationship (§3.3)
    # ------------------------------------------------------------------
    op.create_table(
        "novel_relationship",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("relationship_type", sa.String(length=64), nullable=False),
        sa.Column("source_entity_id", sa.String(length=24), nullable=False),
        sa.Column("target_entity_id", sa.String(length=24), nullable=False),
        sa.Column("is_directed", sa.Boolean(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("properties", sa.JSON(), nullable=True),
        sa.Column("assertion_kind", sa.String(length=50), nullable=False),
        sa.Column("analysis_source", sa.String(length=50), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=3, scale=2), nullable=True),
        sa.Column("review_status", sa.String(length=50), nullable=False),
        sa.Column("state", sa.String(length=50), nullable=False),
        sa.Column("narrative_from_chapter_id", sa.String(length=24), nullable=True),
        sa.Column("narrative_from_revision_id", sa.String(length=24), nullable=True),
        sa.Column("narrative_to_chapter_id", sa.String(length=24), nullable=True),
        sa.Column("narrative_to_revision_id", sa.String(length=24), nullable=True),
        sa.Column("story_time_start", sa.String(length=255), nullable=True),
        sa.Column("story_time_end", sa.String(length=255), nullable=True),
        sa.Column("story_time_note", sa.Text(), nullable=True),
        sa.Column("superseded_by_relationship_id", sa.String(length=24), nullable=True),
        sa.Column("narrative_from_key", sa.String(length=24), nullable=False, server_default=""),
        sa.Column("story_time_key", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("assertion_key", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_updated", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_deleted", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_relationship")),
        sa.UniqueConstraint("id", "project_id", name="uq_novel_relationship_id_project"),
        sa.CheckConstraint("source_entity_id <> target_entity_id", name="ck_novel_relationship_endpoints"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_relationship_project", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["source_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_relationship_source_entity",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["target_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_relationship_target_entity",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["narrative_from_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_relationship_narrative_from_chapter",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["narrative_from_revision_id", "narrative_from_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_relationship_narrative_from_revision",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["narrative_to_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_relationship_narrative_to_chapter",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["narrative_to_revision_id", "narrative_to_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_relationship_narrative_to_revision",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by_relationship_id", "project_id"],
            ["novel_relationship.id", "novel_relationship.project_id"],
            name="fk_novel_relationship_superseded_by",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(op.f("ix_novel_relationship_project_id"), "novel_relationship", ["project_id"], unique=False)
    op.create_index(
        op.f("ix_novel_relationship_relationship_type"), "novel_relationship", ["relationship_type"], unique=False
    )
    op.create_index(
        op.f("ix_novel_relationship_source_entity_id"), "novel_relationship", ["source_entity_id"], unique=False
    )
    op.create_index(
        op.f("ix_novel_relationship_target_entity_id"), "novel_relationship", ["target_entity_id"], unique=False
    )
    op.create_index(
        op.f("ix_novel_relationship_review_status"), "novel_relationship", ["review_status"], unique=False
    )
    op.create_index(op.f("ix_novel_relationship_state"), "novel_relationship", ["state"], unique=False)
    op.create_index(
        op.f("ix_novel_relationship_superseded_by_relationship_id"),
        "novel_relationship",
        ["superseded_by_relationship_id"],
        unique=False,
    )
    op.create_index(op.f("ix_novel_relationship_assertion_key"), "novel_relationship", ["assertion_key"], unique=False)
    op.create_index(op.f("ix_novel_relationship_gmt_deleted"), "novel_relationship", ["gmt_deleted"], unique=False)
    op.create_index(
        "idx_novel_relationship_project_source", "novel_relationship", ["project_id", "source_entity_id"], unique=False
    )
    op.create_index(
        "idx_novel_relationship_project_target", "novel_relationship", ["project_id", "target_entity_id"], unique=False
    )
    op.create_index(
        "idx_novel_relationship_project_type", "novel_relationship", ["project_id", "relationship_type"], unique=False
    )
    op.create_index(
        "idx_novel_relationship_assertion_key", "novel_relationship", ["project_id", "assertion_key"], unique=False
    )
    # DB-level idempotency: only the current ACTIVE assertion is unique (§5).
    op.create_index(
        "uq_novel_relationship_assertion",
        "novel_relationship",
        ["project_id", "assertion_key"],
        unique=True,
        postgresql_where=sa.text("state = 'ACTIVE' AND gmt_deleted IS NULL"),
        sqlite_where=sa.text("state = 'ACTIVE' AND gmt_deleted IS NULL"),
    )

    # ------------------------------------------------------------------
    # Step 5: novel_entity_evidence (§3.5)
    # ------------------------------------------------------------------
    op.create_table(
        "novel_entity_evidence",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("entity_id", sa.String(length=24), nullable=False),
        sa.Column("evidence_id", sa.String(length=24), nullable=False),
        sa.Column("link_type", sa.String(length=50), nullable=False),
        sa.Column("weight", sa.Numeric(precision=3, scale=2), nullable=True),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_entity_evidence")),
        sa.UniqueConstraint("entity_id", "evidence_id", "link_type", name="uq_novel_entity_evidence"),
        sa.ForeignKeyConstraint(
            ["entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_evidence_entity",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_id", "project_id"],
            ["novel_evidence.id", "novel_evidence.project_id"],
            name="fk_novel_entity_evidence_evidence",
            ondelete="CASCADE",
        ),
    )
    op.create_index(op.f("ix_novel_entity_evidence_project_id"), "novel_entity_evidence", ["project_id"], unique=False)
    op.create_index(op.f("ix_novel_entity_evidence_entity_id"), "novel_entity_evidence", ["entity_id"], unique=False)
    op.create_index("idx_novel_entity_evidence_evidence", "novel_entity_evidence", ["evidence_id"], unique=False)

    # ------------------------------------------------------------------
    # Step 6: novel_entity_alias_evidence (§3.5)
    # ------------------------------------------------------------------
    op.create_table(
        "novel_entity_alias_evidence",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("alias_id", sa.String(length=24), nullable=False),
        sa.Column("evidence_id", sa.String(length=24), nullable=False),
        sa.Column("link_type", sa.String(length=50), nullable=False),
        sa.Column("weight", sa.Numeric(precision=3, scale=2), nullable=True),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_entity_alias_evidence")),
        sa.UniqueConstraint("alias_id", "evidence_id", "link_type", name="uq_novel_entity_alias_evidence"),
        sa.ForeignKeyConstraint(
            ["alias_id", "project_id"],
            ["novel_entity_alias.id", "novel_entity_alias.project_id"],
            name="fk_novel_entity_alias_evidence_alias",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_id", "project_id"],
            ["novel_evidence.id", "novel_evidence.project_id"],
            name="fk_novel_entity_alias_evidence_evidence",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        op.f("ix_novel_entity_alias_evidence_project_id"), "novel_entity_alias_evidence", ["project_id"], unique=False
    )
    op.create_index(
        op.f("ix_novel_entity_alias_evidence_alias_id"), "novel_entity_alias_evidence", ["alias_id"], unique=False
    )
    op.create_index(
        "idx_novel_entity_alias_evidence_evidence", "novel_entity_alias_evidence", ["evidence_id"], unique=False
    )

    # ------------------------------------------------------------------
    # Step 7: novel_relationship_evidence (§3.5)
    # ------------------------------------------------------------------
    op.create_table(
        "novel_relationship_evidence",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("relationship_id", sa.String(length=24), nullable=False),
        sa.Column("evidence_id", sa.String(length=24), nullable=False),
        sa.Column("link_type", sa.String(length=50), nullable=False),
        sa.Column("weight", sa.Numeric(precision=3, scale=2), nullable=True),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_relationship_evidence")),
        sa.UniqueConstraint("relationship_id", "evidence_id", "link_type", name="uq_novel_relationship_evidence"),
        sa.ForeignKeyConstraint(
            ["relationship_id", "project_id"],
            ["novel_relationship.id", "novel_relationship.project_id"],
            name="fk_novel_relationship_evidence_relationship",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_id", "project_id"],
            ["novel_evidence.id", "novel_evidence.project_id"],
            name="fk_novel_relationship_evidence_evidence",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        op.f("ix_novel_relationship_evidence_project_id"), "novel_relationship_evidence", ["project_id"], unique=False
    )
    op.create_index(
        op.f("ix_novel_relationship_evidence_relationship_id"),
        "novel_relationship_evidence",
        ["relationship_id"],
        unique=False,
    )
    op.create_index(
        "idx_novel_relationship_evidence_evidence", "novel_relationship_evidence", ["evidence_id"], unique=False
    )

    # ------------------------------------------------------------------
    # Step 8: novel_entity_merge_log (§3.6) — append-only, no gmt_updated/gmt_deleted
    # ------------------------------------------------------------------
    op.create_table(
        "novel_entity_merge_log",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("source_entity_id", sa.String(length=24), nullable=False),
        sa.Column("target_entity_id", sa.String(length=24), nullable=False),
        sa.Column("merge_type", sa.String(length=50), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("source_snapshot", sa.JSON(), nullable=True),
        sa.Column("target_snapshot", sa.JSON(), nullable=True),
        sa.Column("operated_by", sa.String(length=24), nullable=True),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_entity_merge_log")),
        sa.ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_entity_merge_log_project", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["source_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_merge_log_source",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["target_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_merge_log_target",
            ondelete="RESTRICT",
        ),
    )
    op.create_index("idx_novel_entity_merge_log_project", "novel_entity_merge_log", ["project_id"], unique=False)
    op.create_index("idx_novel_entity_merge_log_source", "novel_entity_merge_log", ["source_entity_id"], unique=False)
    op.create_index("idx_novel_entity_merge_log_target", "novel_entity_merge_log", ["target_entity_id"], unique=False)

    # ------------------------------------------------------------------
    # Step 9: novel_knowledge_invalidation_job (§3.8) — task-state table, no gmt_deleted
    # ------------------------------------------------------------------
    op.create_table(
        "novel_knowledge_invalidation_job",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("chapter_id", sa.String(length=24), nullable=False),
        sa.Column("target_revision_id", sa.String(length=24), nullable=False),
        sa.Column("base_revision_id", sa.String(length=24), nullable=True),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.String(length=32), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_updated", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_knowledge_invalidation_job")),
        sa.ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_knowledge_invalidation_job_project", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_knowledge_invalidation_job_chapter",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["target_revision_id", "chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_knowledge_invalidation_job_target_revision",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["base_revision_id", "chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_knowledge_invalidation_job_base_revision",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        op.f("ix_novel_knowledge_invalidation_job_project_id"),
        "novel_knowledge_invalidation_job",
        ["project_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_invalidation_job_chapter_id"),
        "novel_knowledge_invalidation_job",
        ["chapter_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_invalidation_job_target_revision_id"),
        "novel_knowledge_invalidation_job",
        ["target_revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_invalidation_job_base_revision_id"),
        "novel_knowledge_invalidation_job",
        ["base_revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_invalidation_job_status"),
        "novel_knowledge_invalidation_job",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_invalidation_job_next_retry_at"),
        "novel_knowledge_invalidation_job",
        ["next_retry_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_invalidation_job_lease_expires_at"),
        "novel_knowledge_invalidation_job",
        ["lease_expires_at"],
        unique=False,
    )
    op.create_index(
        "idx_novel_invalidation_job_scan", "novel_knowledge_invalidation_job", ["status", "next_retry_at"], unique=False
    )
    op.create_index(
        "idx_novel_invalidation_job_lease",
        "novel_knowledge_invalidation_job",
        ["status", "lease_expires_at"],
        unique=False,
    )
    op.create_index(
        "idx_novel_invalidation_job_project_chapter",
        "novel_knowledge_invalidation_job",
        ["project_id", "chapter_id"],
        unique=False,
    )
    # Do not enqueue the same (chapter, target_revision) twice while active (§5/§10.2).
    op.create_index(
        "uq_novel_invalidation_job_active",
        "novel_knowledge_invalidation_job",
        ["chapter_id", "target_revision_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING','RUNNING','FAILED')"),
        sqlite_where=sa.text("status IN ('PENDING','RUNNING','FAILED')"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    # Drop the nine knowledge tables in reverse creation order (indexes first),
    # then the two composite UNIQUE constraints added to the M1 tables.
    # Nothing here touches M1 tables or their data.

    # Step 9: novel_knowledge_invalidation_job
    op.drop_index("uq_novel_invalidation_job_active", table_name="novel_knowledge_invalidation_job")
    op.drop_index("idx_novel_invalidation_job_project_chapter", table_name="novel_knowledge_invalidation_job")
    op.drop_index("idx_novel_invalidation_job_lease", table_name="novel_knowledge_invalidation_job")
    op.drop_index("idx_novel_invalidation_job_scan", table_name="novel_knowledge_invalidation_job")
    op.drop_index(
        op.f("ix_novel_knowledge_invalidation_job_lease_expires_at"), table_name="novel_knowledge_invalidation_job"
    )
    op.drop_index(
        op.f("ix_novel_knowledge_invalidation_job_next_retry_at"), table_name="novel_knowledge_invalidation_job"
    )
    op.drop_index(op.f("ix_novel_knowledge_invalidation_job_status"), table_name="novel_knowledge_invalidation_job")
    op.drop_index(
        op.f("ix_novel_knowledge_invalidation_job_base_revision_id"), table_name="novel_knowledge_invalidation_job"
    )
    op.drop_index(
        op.f("ix_novel_knowledge_invalidation_job_target_revision_id"), table_name="novel_knowledge_invalidation_job"
    )
    op.drop_index(op.f("ix_novel_knowledge_invalidation_job_chapter_id"), table_name="novel_knowledge_invalidation_job")
    op.drop_index(op.f("ix_novel_knowledge_invalidation_job_project_id"), table_name="novel_knowledge_invalidation_job")
    op.drop_table("novel_knowledge_invalidation_job")

    # Step 8: novel_entity_merge_log
    op.drop_index("idx_novel_entity_merge_log_target", table_name="novel_entity_merge_log")
    op.drop_index("idx_novel_entity_merge_log_source", table_name="novel_entity_merge_log")
    op.drop_index("idx_novel_entity_merge_log_project", table_name="novel_entity_merge_log")
    op.drop_table("novel_entity_merge_log")

    # Step 7: novel_relationship_evidence
    op.drop_index("idx_novel_relationship_evidence_evidence", table_name="novel_relationship_evidence")
    op.drop_index(
        op.f("ix_novel_relationship_evidence_relationship_id"), table_name="novel_relationship_evidence"
    )
    op.drop_index(op.f("ix_novel_relationship_evidence_project_id"), table_name="novel_relationship_evidence")
    op.drop_table("novel_relationship_evidence")

    # Step 6: novel_entity_alias_evidence
    op.drop_index("idx_novel_entity_alias_evidence_evidence", table_name="novel_entity_alias_evidence")
    op.drop_index(op.f("ix_novel_entity_alias_evidence_alias_id"), table_name="novel_entity_alias_evidence")
    op.drop_index(op.f("ix_novel_entity_alias_evidence_project_id"), table_name="novel_entity_alias_evidence")
    op.drop_table("novel_entity_alias_evidence")

    # Step 5: novel_entity_evidence
    op.drop_index("idx_novel_entity_evidence_evidence", table_name="novel_entity_evidence")
    op.drop_index(op.f("ix_novel_entity_evidence_entity_id"), table_name="novel_entity_evidence")
    op.drop_index(op.f("ix_novel_entity_evidence_project_id"), table_name="novel_entity_evidence")
    op.drop_table("novel_entity_evidence")

    # Step 4: novel_relationship
    op.drop_index("uq_novel_relationship_assertion", table_name="novel_relationship")
    op.drop_index("idx_novel_relationship_assertion_key", table_name="novel_relationship")
    op.drop_index("idx_novel_relationship_project_type", table_name="novel_relationship")
    op.drop_index("idx_novel_relationship_project_target", table_name="novel_relationship")
    op.drop_index("idx_novel_relationship_project_source", table_name="novel_relationship")
    op.drop_index(op.f("ix_novel_relationship_gmt_deleted"), table_name="novel_relationship")
    op.drop_index(op.f("ix_novel_relationship_assertion_key"), table_name="novel_relationship")
    op.drop_index(op.f("ix_novel_relationship_superseded_by_relationship_id"), table_name="novel_relationship")
    op.drop_index(op.f("ix_novel_relationship_state"), table_name="novel_relationship")
    op.drop_index(op.f("ix_novel_relationship_review_status"), table_name="novel_relationship")
    op.drop_index(op.f("ix_novel_relationship_target_entity_id"), table_name="novel_relationship")
    op.drop_index(op.f("ix_novel_relationship_source_entity_id"), table_name="novel_relationship")
    op.drop_index(op.f("ix_novel_relationship_relationship_type"), table_name="novel_relationship")
    op.drop_index(op.f("ix_novel_relationship_project_id"), table_name="novel_relationship")
    op.drop_table("novel_relationship")

    # Step 3: novel_entity_alias
    op.drop_index("uq_novel_entity_alias_entity_text_active", table_name="novel_entity_alias")
    op.drop_index("idx_novel_entity_alias_entity", table_name="novel_entity_alias")
    op.drop_index("idx_novel_entity_alias_project_norm", table_name="novel_entity_alias")
    op.drop_index(op.f("ix_novel_entity_alias_gmt_deleted"), table_name="novel_entity_alias")
    op.drop_index(op.f("ix_novel_entity_alias_superseded_by_alias_id"), table_name="novel_entity_alias")
    op.drop_index(op.f("ix_novel_entity_alias_state"), table_name="novel_entity_alias")
    op.drop_index(op.f("ix_novel_entity_alias_review_status"), table_name="novel_entity_alias")
    op.drop_index(op.f("ix_novel_entity_alias_normalized_alias"), table_name="novel_entity_alias")
    op.drop_index(op.f("ix_novel_entity_alias_project_id"), table_name="novel_entity_alias")
    op.drop_table("novel_entity_alias")

    # Step 2: novel_evidence
    op.drop_index("uq_novel_evidence_document_quote", table_name="novel_evidence")
    op.drop_index("uq_novel_evidence_natural_quote", table_name="novel_evidence")
    op.drop_index("uq_novel_evidence_natural_span", table_name="novel_evidence")
    op.drop_index("idx_novel_evidence_quote_hash", table_name="novel_evidence")
    op.drop_index("idx_novel_evidence_project_validity", table_name="novel_evidence")
    op.drop_index("idx_novel_evidence_revision", table_name="novel_evidence")
    op.drop_index("idx_novel_evidence_project_chapter", table_name="novel_evidence")
    op.drop_index(op.f("ix_novel_evidence_gmt_deleted"), table_name="novel_evidence")
    op.drop_index(op.f("ix_novel_evidence_validity_status"), table_name="novel_evidence")
    op.drop_index(op.f("ix_novel_evidence_analysis_run_id"), table_name="novel_evidence")
    op.drop_index(op.f("ix_novel_evidence_quote_hash"), table_name="novel_evidence")
    op.drop_index(op.f("ix_novel_evidence_document_id"), table_name="novel_evidence")
    op.drop_index(op.f("ix_novel_evidence_chapter_id"), table_name="novel_evidence")
    op.drop_index(op.f("ix_novel_evidence_project_id"), table_name="novel_evidence")
    op.drop_table("novel_evidence")

    # Step 1: novel_entity
    op.drop_index("idx_novel_entity_project_status", table_name="novel_entity")
    op.drop_index("idx_novel_entity_project_norm", table_name="novel_entity")
    op.drop_index("idx_novel_entity_project_type", table_name="novel_entity")
    op.drop_index(op.f("ix_novel_entity_gmt_deleted"), table_name="novel_entity")
    op.drop_index(op.f("ix_novel_entity_merged_into_entity_id"), table_name="novel_entity")
    op.drop_index(op.f("ix_novel_entity_review_status"), table_name="novel_entity")
    op.drop_index(op.f("ix_novel_entity_normalized_name"), table_name="novel_entity")
    op.drop_index(op.f("ix_novel_entity_entity_type"), table_name="novel_entity")
    op.drop_index(op.f("ix_novel_entity_project_id"), table_name="novel_entity")
    op.drop_table("novel_entity")

    # Step 0: composite UNIQUE keys on the M1 tables.
    op.drop_constraint("uq_chapter_revision_id_chapter", "chapter_revision", type_="unique")
    op.drop_constraint("uq_novel_chapter_id_project", "novel_chapter", type_="unique")
