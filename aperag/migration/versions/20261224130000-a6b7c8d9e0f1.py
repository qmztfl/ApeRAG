"""add invalidation job strategy and outcome counters

Revision ID: a6b7c8d9e0f1
Revises: f5a6b7c8d9e0
Create Date: 2026-12-24 13:00:00.000000

M2.7.5a: the invalidation job now reports *how* it invalidated knowledge.

``novel_knowledge_invalidation_job`` already carried the whole task state
(``PENDING`` / ``RUNNING`` / ``DONE`` / ``FAILED``, attempt budget, retry
back-off, lease token and expiry), so the Worker / Beat / API wiring of this
milestone needs no new state column. What it could not record is the outcome:

- ``strategy`` — ``NONE`` (first save, nothing replaced), ``DIFF`` (scope derived
  from the revision diff: only evidence whose span the body change touched) or
  ``CHAPTER`` (safe fallback: every ``VALID`` evidence of the superseded
  revisions). NULL means "written before this migration / not run yet".
- ``evidence_marked_stale`` / ``evidence_preserved`` — the counters of the run,
  written in the same statement that marks the job ``DONE``, so they can never
  disagree with the evidence rows.

No existing table is rebuilt, no index is added (the observability queries are
already served by ``idx_novel_invalidation_job_project_chapter`` and the
``(status, ...)`` scan indexes) and ``chapter_revision`` stays append-only.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a6b7c8d9e0f1"
down_revision: Union[str, None] = "f5a6b7c8d9e0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "novel_knowledge_invalidation_job",
        sa.Column("strategy", sa.String(length=50), nullable=True),
    )
    op.add_column(
        "novel_knowledge_invalidation_job",
        sa.Column("evidence_marked_stale", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "novel_knowledge_invalidation_job",
        sa.Column("evidence_preserved", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("novel_knowledge_invalidation_job", "evidence_preserved")
    op.drop_column("novel_knowledge_invalidation_job", "evidence_marked_stale")
    op.drop_column("novel_knowledge_invalidation_job", "strategy")
