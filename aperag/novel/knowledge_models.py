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

"""Novel knowledge-domain ORM models (M2.2).

The nine tables defined here implement the knowledge layer that sits on top of
the M1 novel models (:mod:`aperag.novel.models`): entities, aliases,
relationships, evidence, the three evidence link tables, the append-only merge
log and the invalidation-job compensation table.

Specification source (single source of truth):
``docs/zh-CN/design/novel_knowledge_model_design.md`` (§3 fields, §4 foreign
keys, §5 unique constraints / indexes, §11 migration plan).

Conventions reused from the M1 module and :mod:`aperag.db.models`:
- ``String(24)`` primary keys with a semantic prefix + ``random_id()``.
- ``gmt_created`` / ``gmt_updated`` / ``gmt_deleted`` timestamps; soft delete is
  ``gmt_deleted IS NULL`` (``NovelKnowledgeInvalidationJob`` is a task-state
  table and deliberately has no ``gmt_deleted``).
- Enum columns use ``EnumColumn`` (stored as ``VARCHAR``, no PostgreSQL ENUM).
- "Same project / same chapter" relations use composite unique keys on the
  parent + composite foreign keys on the child (§4.1), never ``ON DELETE SET
  NULL`` for the composite case; nullable historical associations use
  ``RESTRICT`` and强归属 (project/chapter ownership) uses ``CASCADE``.

The models intentionally carry **no service behaviour**: pure schema only.
"""

from enum import Enum

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)

from aperag.db.models import Base, EnumColumn, random_id
from aperag.utils.utils import utc_now


# ---------------------------------------------------------------------------
# Enums (§3)
# ---------------------------------------------------------------------------
class NovelEntityType(str, Enum):
    CHARACTER = "CHARACTER"
    ORGANIZATION = "ORGANIZATION"
    LOCATION = "LOCATION"
    ITEM = "ITEM"
    CREATURE = "CREATURE"
    CONCEPT = "CONCEPT"


class EntityAliasType(str, Enum):
    ALIAS = "ALIAS"
    TITLE = "TITLE"
    NICKNAME = "NICKNAME"
    PSEUDONYM = "PSEUDONYM"
    FORMER_NAME = "FORMER_NAME"
    MISNOMER = "MISNOMER"


class KnowledgeReviewStatus(str, Enum):
    CANDIDATE = "CANDIDATE"  # AI produced, awaiting human confirmation
    CONFIRMED = "CONFIRMED"  # Human confirmed
    REJECTED = "REJECTED"  # Human rejected (kept; suppressed per evidence anchor)
    MERGED = "MERGED"  # The entity was merged into another one


class AnalysisSource(str, Enum):
    AI_EXTRACTED = "AI_EXTRACTED"
    HUMAN_MANUAL = "HUMAN_MANUAL"
    IMPORT_DERIVED = "IMPORT_DERIVED"
    GRAPH_RAG_SYNCED = "GRAPH_RAG_SYNCED"
    MIGRATED = "MIGRATED"


class AssertionKind(str, Enum):
    EXPLICIT = "EXPLICIT"  # Explicitly described in the source text
    INFERRED = "INFERRED"  # AI inferred
    IMPLICIT = "IMPLICIT"  # Implicit / weak evidence


class EvidenceType(str, Enum):
    NARRATION = "NARRATION"
    DIALOGUE = "DIALOGUE"
    EXPLICIT_STATEMENT = "EXPLICIT_STATEMENT"
    INFERRED = "INFERRED"
    PARATEXT = "PARATEXT"
    METADATA = "METADATA"
    GRAPH_DERIVED = "GRAPH_DERIVED"


class EvidenceValidityStatus(str, Enum):
    VALID = "VALID"
    STALE = "STALE"
    INVALIDATED = "INVALIDATED"


class EvidenceLinkType(str, Enum):
    SUPPORTS = "SUPPORTS"
    CONTRADICTS = "CONTRADICTS"
    MENTIONS = "MENTIONS"


class InvalidationJobStatus(str, Enum):
    """Persistent compensation-task state after a chapter body changed (§10.2)."""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    DONE = "DONE"
    FAILED = "FAILED"


class AssertionState(str, Enum):
    """Current-state marker for relationships/aliases.

    Historical rows (``SUPERSEDED``/``RETRACTED``) are kept forever and only
    ``ACTIVE`` participates in the current-state partial unique indexes (§5).
    """

    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    RETRACTED = "RETRACTED"


class MergeOperationType(str, Enum):
    """Entity merge type. SPLIT is a separate flow and is not implemented in M2.1."""

    MANUAL_MERGE = "MANUAL_MERGE"
    AUTO_MERGE = "AUTO_MERGE"


# ---------------------------------------------------------------------------
# 3.1 NovelEntity
# ---------------------------------------------------------------------------
class NovelEntity(Base):
    """A disambiguated knowledge entity inside a novel project."""

    __tablename__ = "novel_entity"
    __table_args__ = (
        # Composite unique key that backs the composite foreign keys (§4.1).
        # Not a partial index: FK targets must be plain unique constraints.
        UniqueConstraint("id", "project_id", name="uq_novel_entity_id_project"),
        # "appearance revision belongs to the declared chapter": the revision and
        # chapter columns must be NULL / non-NULL together (§4.2).
        CheckConstraint(
            "(first_appearance_revision_id IS NULL) = (first_appearance_chapter_id IS NULL)",
            name="ck_novel_entity_first_appearance_pair",
        ),
        CheckConstraint(
            "(last_appearance_revision_id IS NULL) = (last_appearance_chapter_id IS NULL)",
            name="ck_novel_entity_last_appearance_pair",
        ),
        ForeignKeyConstraint(["project_id"], ["novel_project.id"], name="fk_novel_entity_project", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["first_appearance_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_entity_first_appearance_chapter",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["first_appearance_revision_id", "first_appearance_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_entity_first_appearance_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["last_appearance_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_entity_last_appearance_chapter",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["last_appearance_revision_id", "last_appearance_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_entity_last_appearance_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["merged_into_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_merged_into",
            ondelete="RESTRICT",
        ),
        Index("idx_novel_entity_project_type", "project_id", "entity_type"),
        Index("idx_novel_entity_project_norm", "project_id", "normalized_name"),
        Index("idx_novel_entity_project_status", "project_id", "review_status"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "ne" + random_id())
    project_id = Column(String(24), nullable=False, index=True)
    entity_type = Column(EnumColumn(NovelEntityType), nullable=False, index=True)
    name = Column(String(512), nullable=False)  # Canonical display name (original casing/punctuation)
    normalized_name = Column(String(512), nullable=False, index=True)  # Recall/retrieval only (§6.1)
    description = Column(Text, nullable=True)
    attributes = Column(JSON, nullable=True, default=lambda: {})
    assertion_kind = Column(EnumColumn(AssertionKind), nullable=False, default=AssertionKind.EXPLICIT)
    analysis_source = Column(EnumColumn(AnalysisSource), nullable=False, default=AnalysisSource.AI_EXTRACTED)
    confidence = Column(Numeric(3, 2), nullable=True)  # 0.00 - 1.00
    review_status = Column(
        EnumColumn(KnowledgeReviewStatus), nullable=False, default=KnowledgeReviewStatus.CANDIDATE, index=True
    )
    reviewed_by = Column(String(24), nullable=True)  # App-layer relation to user.id
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    review_note = Column(Text, nullable=True)
    first_appearance_chapter_id = Column(String(24), nullable=True)
    first_appearance_revision_id = Column(String(24), nullable=True)
    last_appearance_chapter_id = Column(String(24), nullable=True)
    last_appearance_revision_id = Column(String(24), nullable=True)
    merged_into_entity_id = Column(String(24), nullable=True, index=True)
    has_current_evidence = Column(Boolean, nullable=False, default=False)  # Denormalised (§10)
    row_version = Column(Integer, nullable=False, default=1)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    gmt_updated = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
    gmt_deleted = Column(DateTime(timezone=True), nullable=True, index=True)

    def __repr__(self):
        return f"<NovelEntity(id={self.id}, name={self.name}, entity_type={self.entity_type})>"


# ---------------------------------------------------------------------------
# 3.2 NovelEntityAlias
# ---------------------------------------------------------------------------
class NovelEntityAlias(Base):
    """An alias / title / nickname of an entity, versioned along the narrative axis."""

    __tablename__ = "novel_entity_alias"
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="uq_novel_entity_alias_id_project"),
        ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_entity_alias_project", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_alias_entity",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["narrative_from_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_entity_alias_narrative_from_chapter",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["narrative_from_revision_id", "narrative_from_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_entity_alias_narrative_from_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["narrative_to_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_entity_alias_narrative_to_chapter",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["narrative_to_revision_id", "narrative_to_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_entity_alias_narrative_to_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["superseded_by_alias_id", "project_id"],
            ["novel_entity_alias.id", "novel_entity_alias.project_id"],
            name="fk_novel_entity_alias_superseded_by",
            ondelete="RESTRICT",
        ),
        Index("idx_novel_entity_alias_project_norm", "project_id", "normalized_alias"),
        Index("idx_novel_entity_alias_entity", "entity_id"),
        # Only the current (ACTIVE, non-deleted) alias participates in uniqueness;
        # SUPERSEDED history rows are kept and must not collide (§5).
        Index(
            "uq_novel_entity_alias_entity_text_active",
            "entity_id",
            "normalized_alias",
            "alias_type",
            unique=True,
            postgresql_where=text("state = 'ACTIVE' AND gmt_deleted IS NULL"),
            sqlite_where=text("state = 'ACTIVE' AND gmt_deleted IS NULL"),
        ),
    )

    id = Column(String(24), primary_key=True, default=lambda: "nea" + random_id())
    project_id = Column(String(24), nullable=False, index=True)  # Denormalised for scoped queries
    entity_id = Column(String(24), nullable=False)
    alias_type = Column(EnumColumn(EntityAliasType), nullable=False)
    alias_text = Column(String(512), nullable=False)
    normalized_alias = Column(String(512), nullable=False, index=True)
    description = Column(Text, nullable=True)
    context_hint = Column(Text, nullable=True)  # Disambiguation hint
    assertion_kind = Column(EnumColumn(AssertionKind), nullable=False, default=AssertionKind.EXPLICIT)
    analysis_source = Column(EnumColumn(AnalysisSource), nullable=False, default=AnalysisSource.AI_EXTRACTED)
    confidence = Column(Numeric(3, 2), nullable=True)
    review_status = Column(
        EnumColumn(KnowledgeReviewStatus), nullable=False, default=KnowledgeReviewStatus.CANDIDATE, index=True
    )
    state = Column(EnumColumn(AssertionState), nullable=False, default=AssertionState.ACTIVE, index=True)
    # Narrative (body-version) axis: source marker, no ordering comparison semantics.
    narrative_from_chapter_id = Column(String(24), nullable=True)
    narrative_from_revision_id = Column(String(24), nullable=True)
    narrative_to_chapter_id = Column(String(24), nullable=True)
    narrative_to_revision_id = Column(String(24), nullable=True)
    # Story-time axis (optional).
    story_time_start = Column(String(255), nullable=True)
    story_time_end = Column(String(255), nullable=True)
    superseded_by_alias_id = Column(String(24), nullable=True, index=True)
    row_version = Column(Integer, nullable=False, default=1)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    gmt_updated = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
    gmt_deleted = Column(DateTime(timezone=True), nullable=True, index=True)

    def __repr__(self):
        return f"<NovelEntityAlias(id={self.id}, entity_id={self.entity_id}, alias_text={self.alias_text})>"


# ---------------------------------------------------------------------------
# 3.3 NovelRelationship
# ---------------------------------------------------------------------------
class NovelRelationship(Base):
    """A single relationship assertion, backed by evidence.

    One row is *one assertion* (not a single slot per entity pair): the same pair
    can hold several ``ACTIVE`` assertions across story-time / source chapters,
    each with a distinct deterministic ``assertion_key`` (§3.3).  Duplicate
    analysis reuses the existing ACTIVE row via the partial unique index.
    """

    __tablename__ = "novel_relationship"
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="uq_novel_relationship_id_project"),
        CheckConstraint("source_entity_id <> target_entity_id", name="ck_novel_relationship_endpoints"),
        ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_relationship_project", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["source_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_relationship_source_entity",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["target_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_relationship_target_entity",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["narrative_from_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_relationship_narrative_from_chapter",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["narrative_from_revision_id", "narrative_from_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_relationship_narrative_from_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["narrative_to_chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_relationship_narrative_to_chapter",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["narrative_to_revision_id", "narrative_to_chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_relationship_narrative_to_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["superseded_by_relationship_id", "project_id"],
            ["novel_relationship.id", "novel_relationship.project_id"],
            name="fk_novel_relationship_superseded_by",
            ondelete="RESTRICT",
        ),
        Index("idx_novel_relationship_project_source", "project_id", "source_entity_id"),
        Index("idx_novel_relationship_project_target", "project_id", "target_entity_id"),
        Index("idx_novel_relationship_project_type", "project_id", "relationship_type"),
        Index("idx_novel_relationship_assertion_key", "project_id", "assertion_key"),
        # DB-level idempotency: only the current ACTIVE assertion is unique (§5).
        Index(
            "uq_novel_relationship_assertion",
            "project_id",
            "assertion_key",
            unique=True,
            postgresql_where=text("state = 'ACTIVE' AND gmt_deleted IS NULL"),
            sqlite_where=text("state = 'ACTIVE' AND gmt_deleted IS NULL"),
        ),
    )

    id = Column(String(24), primary_key=True, default=lambda: "nrl" + random_id())
    project_id = Column(String(24), nullable=False, index=True)
    relationship_type = Column(String(64), nullable=False, index=True)  # Controlled vocabulary (§3.7)
    source_entity_id = Column(String(24), nullable=False, index=True)
    target_entity_id = Column(String(24), nullable=False, index=True)
    is_directed = Column(Boolean, nullable=False, default=True)
    description = Column(Text, nullable=True)
    properties = Column(JSON, nullable=True, default=lambda: {})
    assertion_kind = Column(EnumColumn(AssertionKind), nullable=False, default=AssertionKind.EXPLICIT)
    analysis_source = Column(EnumColumn(AnalysisSource), nullable=False, default=AnalysisSource.AI_EXTRACTED)
    confidence = Column(Numeric(3, 2), nullable=True)
    review_status = Column(
        EnumColumn(KnowledgeReviewStatus), nullable=False, default=KnowledgeReviewStatus.CANDIDATE, index=True
    )
    state = Column(EnumColumn(AssertionState), nullable=False, default=AssertionState.ACTIVE, index=True)
    narrative_from_chapter_id = Column(String(24), nullable=True)
    narrative_from_revision_id = Column(String(24), nullable=True)
    narrative_to_chapter_id = Column(String(24), nullable=True)
    narrative_to_revision_id = Column(String(24), nullable=True)
    story_time_start = Column(String(255), nullable=True)
    story_time_end = Column(String(255), nullable=True)
    story_time_note = Column(Text, nullable=True)
    superseded_by_relationship_id = Column(String(24), nullable=True, index=True)
    # Helper columns participating in the idempotency fingerprint.
    narrative_from_key = Column(String(24), nullable=False, default="")  # coalesce(narrative_from_chapter_id, '')
    story_time_key = Column(String(255), nullable=False, default="")  # coalesce(story_time_start, '')
    # sha256 fingerprint: project_id | source | target | type | is_directed | narrative_from_key | story_time_key.
    # Computed by the service layer; uniqueness enforced by the partial unique index above.
    assertion_key = Column(String(64), nullable=False, index=True)
    row_version = Column(Integer, nullable=False, default=1)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    gmt_updated = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
    gmt_deleted = Column(DateTime(timezone=True), nullable=True, index=True)

    def __repr__(self):
        return f"<NovelRelationship(id={self.id}, source={self.source_entity_id}, target={self.target_entity_id})>"


# ---------------------------------------------------------------------------
# 3.4 NovelEvidence
# ---------------------------------------------------------------------------
class NovelEvidence(Base):
    """A traceable evidence item: a span in a revision, or a document-level quote.

    The five CHECK constraints below make the three partial unique indexes in §5
    mutually exclusive and complete (every legal evidence row falls into exactly
    one of the three categories).
    """

    __tablename__ = "novel_evidence"
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="uq_novel_evidence_id_project"),
        # At least one traceable source.
        CheckConstraint("chapter_id IS NOT NULL OR document_id IS NOT NULL", name="ck_novel_evidence_target"),
        # Span bounds are paired and left-closed / right-open: [span_start, span_end).
        CheckConstraint(
            "(span_start IS NULL) = (span_end IS NULL) AND (span_end IS NULL OR span_end >= span_start)",
            name="ck_novel_evidence_span",
        ),
        # A span offset is only meaningful relative to a revision.
        CheckConstraint(
            "span_start IS NULL OR revision_id IS NOT NULL", name="ck_novel_evidence_span_requires_revision"
        ),
        # Version-less evidence must carry a document.
        CheckConstraint(
            "revision_id IS NOT NULL OR document_id IS NOT NULL",
            name="ck_novel_evidence_versionless_requires_document",
        ),
        # Every evidence row needs at least one idempotency anchor (span or quote hash).
        CheckConstraint("span_start IS NOT NULL OR quote_hash IS NOT NULL", name="ck_novel_evidence_anchor"),
        ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_evidence_project", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_evidence_chapter",
            ondelete="CASCADE",
        ),
        # Single-column FK: existence + protect referenced revisions from physical delete.
        ForeignKeyConstraint(
            ["revision_id"], ["chapter_revision.id"], name="fk_novel_evidence_revision", ondelete="RESTRICT"
        ),
        # Composite FK: the revision must belong to the declared chapter.
        ForeignKeyConstraint(
            ["revision_id", "chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_evidence_revision_chapter",
            ondelete="RESTRICT",
        ),
        Index("idx_novel_evidence_project_chapter", "project_id", "chapter_id"),
        Index("idx_novel_evidence_revision", "revision_id"),
        Index("idx_novel_evidence_project_validity", "project_id", "validity_status"),
        Index("idx_novel_evidence_quote_hash", "project_id", "quote_hash"),
        # Category 1: has revision + has span.
        Index(
            "uq_novel_evidence_natural_span",
            "revision_id",
            "evidence_type",
            "span_start",
            "span_end",
            unique=True,
            postgresql_where=text(
                "revision_id IS NOT NULL AND span_start IS NOT NULL AND span_end IS NOT NULL AND gmt_deleted IS NULL"
            ),
            sqlite_where=text(
                "revision_id IS NOT NULL AND span_start IS NOT NULL AND span_end IS NOT NULL AND gmt_deleted IS NULL"
            ),
        ),
        # Category 2: has revision + no span (quote-hash anchored).
        Index(
            "uq_novel_evidence_natural_quote",
            "revision_id",
            "evidence_type",
            "quote_hash",
            unique=True,
            postgresql_where=text(
                "revision_id IS NOT NULL AND span_start IS NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
            ),
            sqlite_where=text(
                "revision_id IS NOT NULL AND span_start IS NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
            ),
        ),
        # Category 3: document-level (no revision). Scope key is document_id, NOT revision_id.
        Index(
            "uq_novel_evidence_document_quote",
            "document_id",
            "evidence_type",
            "quote_hash",
            unique=True,
            postgresql_where=text(
                "revision_id IS NULL AND document_id IS NOT NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
            ),
            sqlite_where=text(
                "revision_id IS NULL AND document_id IS NOT NULL AND quote_hash IS NOT NULL AND gmt_deleted IS NULL"
            ),
        ),
    )

    id = Column(String(24), primary_key=True, default=lambda: "nev" + random_id())
    project_id = Column(String(24), nullable=False, index=True)
    chapter_id = Column(String(24), nullable=True, index=True)
    revision_id = Column(String(24), nullable=True)
    document_id = Column(String(24), nullable=True, index=True)  # App-layer relation to document.id (no FK)
    quote = Column(Text, nullable=True)
    quote_hash = Column(String(64), nullable=True, index=True)  # sha256(quote)
    span_start = Column(Integer, nullable=True)  # Unicode code point offset, inclusive
    span_end = Column(Integer, nullable=True)  # Unicode code point offset, exclusive
    span_unit = Column(String(16), nullable=False, default="char")  # M2.1 only allows "char"
    evidence_type = Column(EnumColumn(EvidenceType), nullable=False, default=EvidenceType.NARRATION)
    confidence = Column(Numeric(3, 2), nullable=True)
    analysis_source = Column(EnumColumn(AnalysisSource), nullable=False)
    analysis_run_id = Column(String(24), nullable=True, index=True)
    validity_status = Column(
        EnumColumn(EvidenceValidityStatus), nullable=False, default=EvidenceValidityStatus.VALID, index=True
    )
    # STALE (body advanced) and INVALIDATED (explicit) are kept as separate field groups.
    stale_reason = Column(Text, nullable=True)
    stale_at = Column(DateTime(timezone=True), nullable=True)
    invalidated_reason = Column(Text, nullable=True)
    invalidated_at = Column(DateTime(timezone=True), nullable=True)
    invalidated_by = Column(String(24), nullable=True)  # App-layer relation to user.id
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    gmt_updated = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
    gmt_deleted = Column(DateTime(timezone=True), nullable=True, index=True)

    def __repr__(self):
        return f"<NovelEvidence(id={self.id}, evidence_type={self.evidence_type}, validity={self.validity_status})>"


# ---------------------------------------------------------------------------
# 3.5 Evidence link tables (three, isomorphic)
# ---------------------------------------------------------------------------
class NovelEntityEvidence(Base):
    """Links an entity to an evidence item."""

    __tablename__ = "novel_entity_evidence"
    __table_args__ = (
        UniqueConstraint("entity_id", "evidence_id", "link_type", name="uq_novel_entity_evidence"),
        ForeignKeyConstraint(
            ["entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_evidence_entity",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["evidence_id", "project_id"],
            ["novel_evidence.id", "novel_evidence.project_id"],
            name="fk_novel_entity_evidence_evidence",
            ondelete="CASCADE",
        ),
        Index("idx_novel_entity_evidence_evidence", "evidence_id"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "neev" + random_id())
    project_id = Column(String(24), nullable=False, index=True)
    entity_id = Column(String(24), nullable=False, index=True)
    evidence_id = Column(String(24), nullable=False)
    link_type = Column(EnumColumn(EvidenceLinkType), nullable=False, default=EvidenceLinkType.SUPPORTS)
    weight = Column(Numeric(3, 2), nullable=True)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    def __repr__(self):
        return f"<NovelEntityEvidence(entity_id={self.entity_id}, evidence_id={self.evidence_id})>"


class NovelEntityAliasEvidence(Base):
    """Links an entity alias to an evidence item."""

    __tablename__ = "novel_entity_alias_evidence"
    __table_args__ = (
        UniqueConstraint("alias_id", "evidence_id", "link_type", name="uq_novel_entity_alias_evidence"),
        ForeignKeyConstraint(
            ["alias_id", "project_id"],
            ["novel_entity_alias.id", "novel_entity_alias.project_id"],
            name="fk_novel_entity_alias_evidence_alias",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["evidence_id", "project_id"],
            ["novel_evidence.id", "novel_evidence.project_id"],
            name="fk_novel_entity_alias_evidence_evidence",
            ondelete="CASCADE",
        ),
        Index("idx_novel_entity_alias_evidence_evidence", "evidence_id"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "naev" + random_id())
    project_id = Column(String(24), nullable=False, index=True)
    alias_id = Column(String(24), nullable=False, index=True)
    evidence_id = Column(String(24), nullable=False)
    link_type = Column(EnumColumn(EvidenceLinkType), nullable=False, default=EvidenceLinkType.SUPPORTS)
    weight = Column(Numeric(3, 2), nullable=True)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    def __repr__(self):
        return f"<NovelEntityAliasEvidence(alias_id={self.alias_id}, evidence_id={self.evidence_id})>"


class NovelRelationshipEvidence(Base):
    """Links a relationship assertion to an evidence item."""

    __tablename__ = "novel_relationship_evidence"
    __table_args__ = (
        UniqueConstraint("relationship_id", "evidence_id", "link_type", name="uq_novel_relationship_evidence"),
        ForeignKeyConstraint(
            ["relationship_id", "project_id"],
            ["novel_relationship.id", "novel_relationship.project_id"],
            name="fk_novel_relationship_evidence_relationship",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["evidence_id", "project_id"],
            ["novel_evidence.id", "novel_evidence.project_id"],
            name="fk_novel_relationship_evidence_evidence",
            ondelete="CASCADE",
        ),
        Index("idx_novel_relationship_evidence_evidence", "evidence_id"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "nrev" + random_id())
    project_id = Column(String(24), nullable=False, index=True)
    relationship_id = Column(String(24), nullable=False, index=True)
    evidence_id = Column(String(24), nullable=False)
    link_type = Column(EnumColumn(EvidenceLinkType), nullable=False, default=EvidenceLinkType.SUPPORTS)
    weight = Column(Numeric(3, 2), nullable=True)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    def __repr__(self):
        return f"<NovelRelationshipEvidence(relationship_id={self.relationship_id}, evidence_id={self.evidence_id})>"


# ---------------------------------------------------------------------------
# 3.6 NovelEntityMergeLog
# ---------------------------------------------------------------------------
class NovelEntityMergeLog(Base):
    """Append-only audit log of an entity merge. Never updated or deleted.

    ``source_entity_id`` / ``target_entity_id`` are NOT NULL: a merge always has
    a disappearing side and a surviving side, and ``ON DELETE RESTRICT`` then
    genuinely prevents the referenced entities from being physically deleted.
    """

    __tablename__ = "novel_entity_merge_log"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_entity_merge_log_project", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["source_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_merge_log_source",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["target_entity_id", "project_id"],
            ["novel_entity.id", "novel_entity.project_id"],
            name="fk_novel_entity_merge_log_target",
            ondelete="RESTRICT",
        ),
        Index("idx_novel_entity_merge_log_project", "project_id"),
        Index("idx_novel_entity_merge_log_source", "source_entity_id"),
        Index("idx_novel_entity_merge_log_target", "target_entity_id"),
    )

    id = Column(String(24), primary_key=True, default=lambda: "neml" + random_id())
    project_id = Column(String(24), nullable=False)
    source_entity_id = Column(String(24), nullable=False)
    target_entity_id = Column(String(24), nullable=False)
    merge_type = Column(EnumColumn(MergeOperationType), nullable=False)
    reason = Column(Text, nullable=True)
    source_snapshot = Column(JSON, nullable=True)  # Pre-merge source snapshot
    target_snapshot = Column(JSON, nullable=True)  # Post-merge target snapshot
    operated_by = Column(String(24), nullable=True)  # App-layer relation to user.id
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    def __repr__(self):
        return f"<NovelEntityMergeLog(id={self.id}, source={self.source_entity_id}, target={self.target_entity_id})>"


# ---------------------------------------------------------------------------
# 3.8 NovelKnowledgeInvalidationJob
# ---------------------------------------------------------------------------
class NovelKnowledgeInvalidationJob(Base):
    """Persistent compensation record for knowledge invalidation (§10.2).

    A row is enqueued in the same transaction that saves a new chapter revision;
    a Celery worker leases it (``lease_token`` fencing), computes the invalidation
    and marks it ``DONE``.  This is a task-state table: it is updated at runtime
    and therefore has no ``gmt_deleted``.
    """

    __tablename__ = "novel_knowledge_invalidation_job"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id"], ["novel_project.id"], name="fk_novel_knowledge_invalidation_job_project", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["chapter_id", "project_id"],
            ["novel_chapter.id", "novel_chapter.project_id"],
            name="fk_novel_knowledge_invalidation_job_chapter",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["target_revision_id", "chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_knowledge_invalidation_job_target_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["base_revision_id", "chapter_id"],
            ["chapter_revision.id", "chapter_revision.chapter_id"],
            name="fk_novel_knowledge_invalidation_job_base_revision",
            ondelete="RESTRICT",
        ),
        Index("idx_novel_invalidation_job_scan", "status", "next_retry_at"),
        Index("idx_novel_invalidation_job_lease", "status", "lease_expires_at"),
        Index("idx_novel_invalidation_job_project_chapter", "project_id", "chapter_id"),
        # Do not enqueue the same (chapter, target_revision) twice while active.
        Index(
            "uq_novel_invalidation_job_active",
            "chapter_id",
            "target_revision_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING','RUNNING','FAILED')"),
            sqlite_where=text("status IN ('PENDING','RUNNING','FAILED')"),
        ),
    )

    id = Column(String(24), primary_key=True, default=lambda: "nkij" + random_id())
    project_id = Column(String(24), nullable=False, index=True)
    chapter_id = Column(String(24), nullable=False, index=True)
    target_revision_id = Column(String(24), nullable=False, index=True)  # The new revision that triggers invalidation
    base_revision_id = Column(
        String(24), nullable=True, index=True
    )  # The revision replaced by this save (NULL on first save)
    status = Column(
        EnumColumn(InvalidationJobStatus), nullable=False, default=InvalidationJobStatus.PENDING, index=True
    )
    attempt_count = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=5)
    last_error = Column(Text, nullable=True)
    next_retry_at = Column(DateTime(timezone=True), nullable=True, index=True)
    lease_token = Column(String(32), nullable=True)  # Fencing token while RUNNING
    lease_expires_at = Column(DateTime(timezone=True), nullable=True, index=True)  # Lease for crash recovery
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    gmt_created = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    gmt_updated = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    def __repr__(self):
        return f"<NovelKnowledgeInvalidationJob(id={self.id}, chapter_id={self.chapter_id}, status={self.status})>"
