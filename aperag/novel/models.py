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

"""Novel module ORM models.

This module defines the first batch of novel-domain models. They reuse the
existing ``Base`` from :mod:`aperag.db.models` so that Alembic autogenerate can
discover them once ``aperag.novel.models`` is imported by the migration env.

Design notes:
- Primary keys follow the ApeRAG convention: ``String(24)`` with a semantic
  prefix and the shared ``random_id()`` generator.
- Timestamps follow the ApeRAG convention: ``gmt_created`` / ``gmt_updated`` /
  ``gmt_deleted`` (``DateTime(timezone=True)``), soft delete = ``gmt_deleted IS NULL``.
- Intra-module relations rely on real database foreign keys (not only ORM
  relationships). Cross-module references (user_id / collection_id /
  document_id) are maintained at the application layer, consistent with the
  rest of ApeRAG.
"""

from enum import Enum

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)

from aperag.db.models import Base, EnumColumn, random_id
from aperag.utils.utils import utc_now


class NovelProjectStatus(str, Enum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"


class NovelVolumeStatus(str, Enum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"


class NovelChapterStatus(str, Enum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"


class RevisionSourceType(str, Enum):
    MANUAL = "MANUAL"
    IMPORT = "IMPORT"
    AI_GENERATE = "AI_GENERATE"
    RESTORE = "RESTORE"


class ImportJobStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class DocumentSyncStatus(str, Enum):
    """State of the mirror :class:`~aperag.db.models.Document` for a chapter.

    A chapter's body is persisted as a :class:`ChapterRevision` first; the
    ApeRAG ``Document`` (used for retrieval/indexing) is updated afterwards. The
    two can therefore drift, and this enum records that drift so it can be
    detected and retried.
    """

    PENDING = "PENDING"  # A newer revision exists but the Document is not updated yet
    SYNCED = "SYNCED"  # Document reflects ``document_synced_revision_id``
    FAILED = "FAILED"  # The last Document sync attempt failed (see document_sync_error)


class NovelProject(Base):
    """A novel project. Owns exactly one dedicated Collection (1:1).

    A NovelProject is NOT a Collection; it merely references its dedicated
    collection via ``collection_id``.
    """

    __tablename__ = "novel_project"
    __table_args__ = (
        # One dedicated collection per project. PostgreSQL treats NULLs as
        # distinct, so a plain unique constraint allows multiple projects that
        # have not created their collection yet.
        UniqueConstraint("collection_id", name="uq_novel_project_collection"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "np" + random_id())
    user_id = Column(String(24), nullable=False, index=True)  # Owner; app-layer relation to user.id
    title = Column(String(256), nullable=False)
    description = Column(Text, nullable=True)
    genre = Column(String(64), nullable=True)
    status = Column(EnumColumn(NovelProjectStatus), nullable=False, default=NovelProjectStatus.DRAFT, index=True)
    settings = Column(JSON, nullable=True, default=lambda: {})  # Extensible project configuration
    collection_id = Column(String(24), nullable=True)  # Dedicated Collection id; app-layer relation
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    gmt_updated = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
    gmt_deleted = Column(DateTime(timezone=True), nullable=True, index=True)

    def __repr__(self):
        return f"<NovelProject(id={self.id}, title={self.title}, status={self.status})>"


class NovelVolume(Base):
    """A volume (卷) groups chapters inside a project."""

    __tablename__ = "novel_volume"
    __table_args__ = (
        UniqueConstraint("project_id", "volume_number", name="uq_novel_volume_project_number"),
        Index("idx_novel_volume_project_sort", "project_id", "sort_order"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "nv" + random_id())
    project_id = Column(String(24), ForeignKey("novel_project.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(256), nullable=False)
    volume_number = Column(Integer, nullable=False)
    description = Column(Text, nullable=True)
    sort_order = Column(Integer, nullable=False, default=0)
    status = Column(EnumColumn(NovelVolumeStatus), nullable=False, default=NovelVolumeStatus.DRAFT, index=True)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    gmt_updated = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    def __repr__(self):
        return f"<NovelVolume(id={self.id}, project_id={self.project_id}, number={self.volume_number})>"


class NovelChapter(Base):
    """A chapter is a stable business object: editing the body never changes its id.

    The current body is always referenced by ``current_revision_id`` which points
    at an immutable :class:`ChapterRevision`. The relation is circular with
    ``ChapterRevision.chapter_id``; the FK on this side is deferred via
    ``use_alter=True`` so both tables can be created in any order.
    """

    __tablename__ = "novel_chapter"
    __table_args__ = (
        # Composite unique key backing the composite foreign keys of the M2.2
        # knowledge tables (§4.1). Plain unique constraint (not partial): foreign
        # key targets must be non-partial. ``id`` is already the primary key, so
        # this is trivially satisfied and safe to add.
        UniqueConstraint("id", "project_id", name="uq_novel_chapter_id_project"),
        # chapter_number is unique within a project, but only for active
        # (non soft-deleted) chapters, so numbers can be reused after deletion.
        Index(
            "uq_novel_chapter_project_number_active",
            "project_id",
            "chapter_number",
            unique=True,
            postgresql_where=text("gmt_deleted IS NULL"),
        ),
        Index("idx_novel_chapter_project_sort", "project_id", "sort_order"),
        Index("idx_novel_chapter_volume_sort", "volume_id", "sort_order"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "nc" + random_id())
    project_id = Column(String(24), ForeignKey("novel_project.id", ondelete="CASCADE"), nullable=False, index=True)
    volume_id = Column(String(24), ForeignKey("novel_volume.id", ondelete="SET NULL"), nullable=True, index=True)
    chapter_number = Column(Integer, nullable=False)
    title = Column(String(512), nullable=False)
    summary = Column(Text, nullable=True)
    status = Column(EnumColumn(NovelChapterStatus), nullable=False, default=NovelChapterStatus.DRAFT, index=True)
    current_revision_id = Column(
        String(24),
        ForeignKey(
            "chapter_revision.id",
            name="fk_novel_chapter_current_revision",
            use_alter=True,
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    document_id = Column(String(24), nullable=True, index=True)  # App-layer relation to document.id
    # Mirror-Document synchronization state (see DocumentSyncStatus).
    document_sync_status = Column(
        EnumColumn(DocumentSyncStatus), nullable=False, default=DocumentSyncStatus.PENDING, index=True
    )
    document_synced_revision_id = Column(String(24), nullable=True)  # Revision currently reflected by document_id
    document_sync_error = Column(Text, nullable=True)  # Last sync failure reason (for observability/retry)
    word_count = Column(Integer, nullable=False, default=0)
    sort_order = Column(Integer, nullable=False, default=0)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    gmt_updated = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
    gmt_deleted = Column(DateTime(timezone=True), nullable=True, index=True)

    def __repr__(self):
        return f"<NovelChapter(id={self.id}, project_id={self.project_id}, number={self.chapter_number})>"


class ChapterRevision(Base):
    """An immutable body revision of a chapter.

    Revisions are append-only: they are never overwritten and carry no update or
    soft-delete timestamps. Revision numbers are unique per chapter.
    """

    __tablename__ = "chapter_revision"
    __table_args__ = (
        # Composite unique key backing the composite foreign keys of the M2.2
        # knowledge tables (§4.1): a revision must belong to the declared chapter.
        UniqueConstraint("id", "chapter_id", name="uq_chapter_revision_id_chapter"),
        UniqueConstraint("chapter_id", "revision_number", name="uq_chapter_revision_chapter_number"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "cr" + random_id())
    chapter_id = Column(String(24), ForeignKey("novel_chapter.id", ondelete="CASCADE"), nullable=False, index=True)
    revision_number = Column(Integer, nullable=False)
    content_hash = Column(String(64), nullable=False, index=True)  # SHA-256 hex of the content
    content_path = Column(Text, nullable=True, index=True)  # Object store path
    content_format = Column(String(32), nullable=False, default="markdown")
    word_count = Column(Integer, nullable=False, default=0)
    change_summary = Column(Text, nullable=True)
    source_type = Column(EnumColumn(RevisionSourceType), nullable=False)
    import_job_id = Column(
        String(24), ForeignKey("novel_import_job.id", ondelete="SET NULL"), nullable=True, index=True
    )
    base_revision_id = Column(
        String(24), ForeignKey("chapter_revision.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by = Column(String(24), nullable=True)  # App-layer relation to user.id
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    def __repr__(self):
        return f"<ChapterRevision(id={self.id}, chapter_id={self.chapter_id}, number={self.revision_number})>"


class NovelImportJob(Base):
    """An import task that can produce multiple chapters and multiple revisions."""

    __tablename__ = "novel_import_job"
    __table_args__ = (
        Index("idx_novel_import_job_project_status", "project_id", "status"),
        Index("idx_novel_import_job_status_created", "status", "gmt_created"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "nij" + random_id())
    project_id = Column(String(24), ForeignKey("novel_project.id", ondelete="CASCADE"), nullable=False, index=True)
    source_path = Column(Text, nullable=True)
    source_filename = Column(String(512), nullable=False)
    source_format = Column(String(32), nullable=False)
    status = Column(EnumColumn(ImportJobStatus), nullable=False, default=ImportJobStatus.PENDING, index=True)
    progress = Column(Integer, nullable=False, default=0)  # 0-100
    options = Column(JSON, nullable=True, default=lambda: {})  # Import options (extensible)
    result_summary = Column(JSON, nullable=True)  # e.g. chapters/versions created
    error_message = Column(Text, nullable=True)
    created_by = Column(String(24), nullable=True)  # App-layer relation to user.id
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    def __repr__(self):
        return f"<NovelImportJob(id={self.id}, project_id={self.project_id}, status={self.status})>"
