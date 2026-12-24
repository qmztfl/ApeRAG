"""add novel knowledge extraction run and review log tables

Revision ID: f5a6b7c8d9e0
Revises: e4f5a6b7c8d9
Create Date: 2026-12-24 12:00:00.000000

M2.7.2: novel knowledge extraction run management and immutable review audit.

Creates exactly two new tables on top of the M2.2 knowledge schema:

- ``novel_knowledge_extraction_run`` — one row per extraction *configuration*
  of one chapter revision. ``(project_id, idempotency_key)`` is a permanent
  unique constraint (same configuration == same run), while the partial unique
  index ``uq_novel_extraction_run_active`` on ``(chapter_id, revision_id)``
  restricted to ``status IN ('PENDING','RUNNING')`` allows only one *active* run
  per revision. A later prompt version is a different key, hence a new row, so
  re-extraction is not blocked by history.
- ``novel_knowledge_review_log`` — append-only review audit. A CHECK constraint
  enforces exactly one of ``entity_id`` / ``alias_id`` / ``relationship_id``,
  and the table has no ``gmt_updated`` / ``gmt_deleted`` column.

The composite (id, owner) unique keys these foreign keys point at already exist
from ``e4f5a6b7c8d9`` (``uq_novel_chapter_id_project``,
``uq_chapter_revision_id_chapter``, ``uq_novel_entity_id_project``,
``uq_novel_entity_alias_id_project``, ``uq_novel_relationship_id_project``), so
no existing table, column or constraint is modified here.

Conventions reused from ``e4f5a6b7c8d9``: enum columns are plain
``sa.String(length=50)`` (no PostgreSQL ENUM type), timestamps carry
``server_default=sa.text('NOW()')``, integer columns that the ORM gives a
scalar default carry the matching ``server_default`` string, and partial unique
indexes declare textually identical ``postgresql_where`` / ``sqlite_where``
predicates.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f5a6b7c8d9e0"
down_revision: Union[str, None] = "e4f5a6b7c8d9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ------------------------------------------------------------------
    # Step 1: novel_knowledge_extraction_run (§3.9)
    # ------------------------------------------------------------------
    op.create_table(
        "novel_knowledge_extraction_run",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("chapter_id", sa.String(length=24), nullable=False),
        sa.Column("revision_id", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False, server_default="v1"),
        sa.Column("lease_owner", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("model_snapshot", sa.JSON(), nullable=True),
        sa.Column("provider_snapshot", sa.JSON(), nullable=True),
        sa.Column("result_counts", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=24), nullable=True),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("gmt_updated", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_knowledge_extraction_run")),
        sa.UniqueConstraint(
            "project_id", "idempotency_key", name="uq_novel_extraction_run_idempotency"
        ),
        sa.CheckConstraint("attempt >= 0", name="ck_novel_extraction_run_attempt"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_extraction_run_project", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_extraction_run_chapter",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["revision_id", "chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_extraction_run_revision",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        op.f("ix_novel_knowledge_extraction_run_project_id"),
        "novel_knowledge_extraction_run",
        ["project_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_extraction_run_chapter_id"),
        "novel_knowledge_extraction_run",
        ["chapter_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_extraction_run_revision_id"),
        "novel_knowledge_extraction_run",
        ["revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_extraction_run_status"),
        "novel_knowledge_extraction_run",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_novel_knowledge_extraction_run_lease_expires_at"),
        "novel_knowledge_extraction_run",
        ["lease_expires_at"],
        unique=False,
    )
    op.create_index(
        "idx_novel_extraction_run_project_status",
        "novel_knowledge_extraction_run",
        ["project_id", "status"],
        unique=False,
    )
    op.create_index(
        "idx_novel_extraction_run_project_chapter",
        "novel_knowledge_extraction_run",
        ["project_id", "chapter_id"],
        unique=False,
    )
    op.create_index(
        "idx_novel_extraction_run_lease",
        "novel_knowledge_extraction_run",
        ["status", "lease_expires_at"],
        unique=False,
    )
    # At most one active run per revision; terminal history rows do not collide.
    op.create_index(
        "uq_novel_extraction_run_active",
        "novel_knowledge_extraction_run",
        ["chapter_id", "revision_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING','RUNNING')"),
        sqlite_where=sa.text("status IN ('PENDING','RUNNING')"),
    )

    # ------------------------------------------------------------------
    # Step 2: novel_knowledge_review_log (§3.10) — append-only, no timestamps
    # ------------------------------------------------------------------
    op.create_table(
        "novel_knowledge_review_log",
        sa.Column("id", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.String(length=24), nullable=False),
        sa.Column("entity_id", sa.String(length=24), nullable=True),
        sa.Column("alias_id", sa.String(length=24), nullable=True),
        sa.Column("relationship_id", sa.String(length=24), nullable=True),
        sa.Column("decision", sa.String(length=50), nullable=False),
        sa.Column("before_snapshot", sa.JSON(), nullable=True),
        sa.Column("after_snapshot", sa.JSON(), nullable=True),
        sa.Column("row_version_before", sa.Integer(), nullable=False),
        sa.Column("row_version_after", sa.Integer(), nullable=False),
        sa.Column("reviewed_by", sa.String(length=24), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("gmt_created", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_novel_knowledge_review_log")),
        sa.CheckConstraint(
            "(entity_id IS NOT NULL AND alias_id IS NULL AND relationship_id IS NULL)"
            " OR (entity_id IS NULL AND alias_id IS NOT NULL AND relationship_id IS NULL)"
            " OR (entity_id IS NULL AND alias_id IS NULL AND relationship_id IS NOT NULL)",
            name="ck_novel_review_log_single_target",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_review_log_project", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_review_log_entity",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["alias_id", "project_id"],
            ["novel_entity_alias.id", "novel_entity_alias.project_id"],
            name="fk_novel_review_log_alias",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["relationship_id", "project_id"],
            ["novel_relationship.id", "novel_relationship.project_id"],
            name="fk_novel_review_log_relationship",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        op.f("ix_novel_knowledge_review_log_project_id"),
        "novel_knowledge_review_log",
        ["project_id"],
        unique=False,
    )
    op.create_index(
        "idx_novel_review_log_project",
        "novel_knowledge_review_log",
        ["project_id", "gmt_created"],
        unique=False,
    )
    op.create_index("idx_novel_review_log_entity", "novel_knowledge_review_log", ["entity_id"], unique=False)
    op.create_index("idx_novel_review_log_alias", "novel_knowledge_review_log", ["alias_id"], unique=False)
    op.create_index(
        "idx_novel_review_log_relationship", "novel_knowledge_review_log", ["relationship_id"], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    # Step 2: novel_knowledge_review_log
    op.drop_index("idx_novel_review_log_relationship", table_name="novel_knowledge_review_log")
    op.drop_index("idx_novel_review_log_alias", table_name="novel_knowledge_review_log")
    op.drop_index("idx_novel_review_log_entity", table_name="novel_knowledge_review_log")
    op.drop_index("idx_novel_review_log_project", table_name="novel_knowledge_review_log")
    op.drop_index(
        op.f("ix_novel_knowledge_review_log_project_id"), table_name="novel_knowledge_review_log"
    )
    op.drop_table("novel_knowledge_review_log")

    # Step 1: novel_knowledge_extraction_run
    op.drop_index("uq_novel_extraction_run_active", table_name="novel_knowledge_extraction_run")
    op.drop_index("idx_novel_extraction_run_lease", table_name="novel_knowledge_extraction_run")
    op.drop_index("idx_novel_extraction_run_project_chapter", table_name="novel_knowledge_extraction_run")
    op.drop_index("idx_novel_extraction_run_project_status", table_name="novel_knowledge_extraction_run")
    op.drop_index(
        op.f("ix_novel_knowledge_extraction_run_lease_expires_at"),
        table_name="novel_knowledge_extraction_run",
    )
    op.drop_index(
        op.f("ix_novel_knowledge_extraction_run_status"), table_name="novel_knowledge_extraction_run"
    )
    op.drop_index(
        op.f("ix_novel_knowledge_extraction_run_revision_id"), table_name="novel_knowledge_extraction_run"
    )
    op.drop_index(
        op.f("ix_novel_knowledge_extraction_run_chapter_id"), table_name="novel_knowledge_extraction_run"
    )
    op.drop_index(
        op.f("ix_novel_knowledge_extraction_run_project_id"), table_name="novel_knowledge_extraction_run"
    )
    op.drop_table("novel_knowledge_extraction_run")
