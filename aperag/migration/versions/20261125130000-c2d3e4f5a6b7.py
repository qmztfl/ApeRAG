"""add novel chapter document sync fields

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
Create Date: 2026-11-25 13:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c2d3e4f5a6b7"
down_revision: Union[str, None] = "b1c2d3e4f5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "novel_chapter",
        sa.Column("document_sync_status", sa.String(length=50), nullable=False, server_default="PENDING"),
    )
    op.add_column(
        "novel_chapter",
        sa.Column("document_synced_revision_id", sa.String(length=24), nullable=True),
    )
    op.add_column(
        "novel_chapter",
        sa.Column("document_sync_error", sa.Text(), nullable=True),
    )
    op.create_index(
        op.f("ix_novel_chapter_document_sync_status"),
        "novel_chapter",
        ["document_sync_status"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_novel_chapter_document_sync_status"), table_name="novel_chapter")
    op.drop_column("novel_chapter", "document_sync_error")
    op.drop_column("novel_chapter", "document_synced_revision_id")
    op.drop_column("novel_chapter", "document_sync_status")
