"""add novel core tables

Revision ID: b1c2d3e4f5a6
Revises: a1b2c3d4e5f6
Create Date: 2026-11-25 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b1c2d3e4f5a6'
down_revision: Union[str, None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'novel_project',
        sa.Column('id', sa.String(length=24), nullable=False),
        sa.Column('user_id', sa.String(length=24), nullable=False),
        sa.Column('title', sa.String(length=256), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('genre', sa.String(length=64), nullable=True),
        sa.Column('status', sa.String(length=50), nullable=False),
        sa.Column('settings', sa.JSON(), nullable=True),
        sa.Column('collection_id', sa.String(length=24), nullable=True),
        sa.Column('gmt_created', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.Column('gmt_updated', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.Column('gmt_deleted', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_novel_project')),
        sa.UniqueConstraint('collection_id', name='uq_novel_project_collection'),
    )
    op.create_index(op.f('ix_novel_project_user_id'), 'novel_project', ['user_id'], unique=False)
    op.create_index(op.f('ix_novel_project_status'), 'novel_project', ['status'], unique=False)
    op.create_index(op.f('ix_novel_project_gmt_deleted'), 'novel_project', ['gmt_deleted'], unique=False)

    op.create_table(
        'novel_import_job',
        sa.Column('id', sa.String(length=24), nullable=False),
        sa.Column('project_id', sa.String(length=24), nullable=False),
        sa.Column('source_path', sa.Text(), nullable=True),
        sa.Column('source_filename', sa.String(length=512), nullable=False),
        sa.Column('source_format', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=50), nullable=False),
        sa.Column('progress', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('options', sa.JSON(), nullable=True),
        sa.Column('result_summary', sa.JSON(), nullable=True),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('created_by', sa.String(length=24), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('gmt_created', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_novel_import_job')),
        sa.ForeignKeyConstraint(
            ['project_id'], ['novel_project.id'], name='fk_novel_import_job_project', ondelete='CASCADE'
        ),
    )
    op.create_index(op.f('ix_novel_import_job_project_id'), 'novel_import_job', ['project_id'], unique=False)
    op.create_index(op.f('ix_novel_import_job_status'), 'novel_import_job', ['status'], unique=False)
    op.create_index('idx_novel_import_job_project_status', 'novel_import_job', ['project_id', 'status'], unique=False)
    op.create_index('idx_novel_import_job_status_created', 'novel_import_job', ['status', 'gmt_created'], unique=False)

    op.create_table(
        'novel_volume',
        sa.Column('id', sa.String(length=24), nullable=False),
        sa.Column('project_id', sa.String(length=24), nullable=False),
        sa.Column('title', sa.String(length=256), nullable=False),
        sa.Column('volume_number', sa.Integer(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('status', sa.String(length=50), nullable=False),
        sa.Column('gmt_created', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.Column('gmt_updated', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_novel_volume')),
        sa.ForeignKeyConstraint(['project_id'], ['novel_project.id'], name='fk_novel_volume_project', ondelete='CASCADE'),
        sa.UniqueConstraint('project_id', 'volume_number', name='uq_novel_volume_project_number'),
    )
    op.create_index(op.f('ix_novel_volume_project_id'), 'novel_volume', ['project_id'], unique=False)
    op.create_index(op.f('ix_novel_volume_status'), 'novel_volume', ['status'], unique=False)
    op.create_index('idx_novel_volume_project_sort', 'novel_volume', ['project_id', 'sort_order'], unique=False)

    op.create_table(
        'novel_chapter',
        sa.Column('id', sa.String(length=24), nullable=False),
        sa.Column('project_id', sa.String(length=24), nullable=False),
        sa.Column('volume_id', sa.String(length=24), nullable=True),
        sa.Column('chapter_number', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=512), nullable=False),
        sa.Column('summary', sa.Text(), nullable=True),
        sa.Column('status', sa.String(length=50), nullable=False),
        sa.Column('current_revision_id', sa.String(length=24), nullable=True),
        sa.Column('document_id', sa.String(length=24), nullable=True),
        sa.Column('word_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('gmt_created', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.Column('gmt_updated', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.Column('gmt_deleted', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_novel_chapter')),
        sa.ForeignKeyConstraint(['project_id'], ['novel_project.id'], name='fk_novel_chapter_project', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['volume_id'], ['novel_volume.id'], name='fk_novel_chapter_volume', ondelete='SET NULL'),
    )
    op.create_index(op.f('ix_novel_chapter_project_id'), 'novel_chapter', ['project_id'], unique=False)
    op.create_index(op.f('ix_novel_chapter_volume_id'), 'novel_chapter', ['volume_id'], unique=False)
    op.create_index(op.f('ix_novel_chapter_status'), 'novel_chapter', ['status'], unique=False)
    op.create_index(op.f('ix_novel_chapter_current_revision_id'), 'novel_chapter', ['current_revision_id'], unique=False)
    op.create_index(op.f('ix_novel_chapter_document_id'), 'novel_chapter', ['document_id'], unique=False)
    op.create_index(op.f('ix_novel_chapter_gmt_deleted'), 'novel_chapter', ['gmt_deleted'], unique=False)
    op.create_index('idx_novel_chapter_project_sort', 'novel_chapter', ['project_id', 'sort_order'], unique=False)
    op.create_index('idx_novel_chapter_volume_sort', 'novel_chapter', ['volume_id', 'sort_order'], unique=False)
    op.create_index(
        'uq_novel_chapter_project_number_active',
        'novel_chapter',
        ['project_id', 'chapter_number'],
        unique=True,
        postgresql_where=sa.text('gmt_deleted IS NULL'),
    )

    op.create_table(
        'chapter_revision',
        sa.Column('id', sa.String(length=24), nullable=False),
        sa.Column('chapter_id', sa.String(length=24), nullable=False),
        sa.Column('revision_number', sa.Integer(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('content_path', sa.Text(), nullable=True),
        sa.Column('content_format', sa.String(length=32), nullable=False),
        sa.Column('word_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('change_summary', sa.Text(), nullable=True),
        sa.Column('source_type', sa.String(length=50), nullable=False),
        sa.Column('import_job_id', sa.String(length=24), nullable=True),
        sa.Column('base_revision_id', sa.String(length=24), nullable=True),
        sa.Column('created_by', sa.String(length=24), nullable=True),
        sa.Column('gmt_created', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_chapter_revision')),
        sa.ForeignKeyConstraint(['chapter_id'], ['novel_chapter.id'], name='fk_chapter_revision_chapter', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(
            ['import_job_id'], ['novel_import_job.id'], name='fk_chapter_revision_import_job', ondelete='SET NULL'
        ),
        sa.ForeignKeyConstraint(
            ['base_revision_id'], ['chapter_revision.id'], name='fk_chapter_revision_base_revision', ondelete='SET NULL'
        ),
        sa.UniqueConstraint('chapter_id', 'revision_number', name='uq_chapter_revision_chapter_number'),
    )
    op.create_index(op.f('ix_chapter_revision_chapter_id'), 'chapter_revision', ['chapter_id'], unique=False)
    op.create_index(op.f('ix_chapter_revision_content_hash'), 'chapter_revision', ['content_hash'], unique=False)
    op.create_index(op.f('ix_chapter_revision_import_job_id'), 'chapter_revision', ['import_job_id'], unique=False)
    op.create_index(op.f('ix_chapter_revision_base_revision_id'), 'chapter_revision', ['base_revision_id'], unique=False)

    # Deferred foreign key for the circular relation
    # NovelChapter.current_revision_id <-> ChapterRevision.chapter_id.
    # Added after both tables exist.
    op.create_foreign_key(
        'fk_novel_chapter_current_revision',
        'novel_chapter',
        'chapter_revision',
        ['current_revision_id'],
        ['id'],
        ondelete='SET NULL',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('fk_novel_chapter_current_revision', 'novel_chapter', type_='foreignkey')

    op.drop_index(op.f('ix_chapter_revision_base_revision_id'), table_name='chapter_revision')
    op.drop_index(op.f('ix_chapter_revision_import_job_id'), table_name='chapter_revision')
    op.drop_index(op.f('ix_chapter_revision_content_hash'), table_name='chapter_revision')
    op.drop_index(op.f('ix_chapter_revision_chapter_id'), table_name='chapter_revision')
    op.drop_table('chapter_revision')

    op.drop_index('uq_novel_chapter_project_number_active', table_name='novel_chapter', postgresql_where=sa.text('gmt_deleted IS NULL'))
    op.drop_index('idx_novel_chapter_volume_sort', table_name='novel_chapter')
    op.drop_index('idx_novel_chapter_project_sort', table_name='novel_chapter')
    op.drop_index(op.f('ix_novel_chapter_gmt_deleted'), table_name='novel_chapter')
    op.drop_index(op.f('ix_novel_chapter_document_id'), table_name='novel_chapter')
    op.drop_index(op.f('ix_novel_chapter_current_revision_id'), table_name='novel_chapter')
    op.drop_index(op.f('ix_novel_chapter_status'), table_name='novel_chapter')
    op.drop_index(op.f('ix_novel_chapter_volume_id'), table_name='novel_chapter')
    op.drop_index(op.f('ix_novel_chapter_project_id'), table_name='novel_chapter')
    op.drop_table('novel_chapter')

    op.drop_index('idx_novel_volume_project_sort', table_name='novel_volume')
    op.drop_index(op.f('ix_novel_volume_status'), table_name='novel_volume')
    op.drop_index(op.f('ix_novel_volume_project_id'), table_name='novel_volume')
    op.drop_table('novel_volume')

    op.drop_index('idx_novel_import_job_status_created', table_name='novel_import_job')
    op.drop_index('idx_novel_import_job_project_status', table_name='novel_import_job')
    op.drop_index(op.f('ix_novel_import_job_status'), table_name='novel_import_job')
    op.drop_index(op.f('ix_novel_import_job_project_id'), table_name='novel_import_job')
    op.drop_table('novel_import_job')

    op.drop_index(op.f('ix_novel_project_gmt_deleted'), table_name='novel_project')
    op.drop_index(op.f('ix_novel_project_status'), table_name='novel_project')
    op.drop_index(op.f('ix_novel_project_user_id'), table_name='novel_project')
    op.drop_table('novel_project')
