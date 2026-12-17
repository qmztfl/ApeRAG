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

"""Candidate query service for novel knowledge (M2.4.3).

Read-only counterpart of the M2.4.2 review service: it lists Entity, Alias and
Relationship candidates of one NovelProject with optional filters, stable
pagination and an Evidence summary per item.

Filter semantics (all optional, composable AND):

- ``review_status`` -- candidate status (defaults to no filter, callers usually
  pass ``CANDIDATE``);
- ``chapter_id`` -- keep candidates linked to at least one evidence of that
  chapter;
- ``revision_id`` -- keep candidates linked to at least one evidence of that
  revision;
- ``evidence_id`` -- keep candidates linked to that exact evidence.

Chapter / revision / evidence filters are resolved through the project
ownership chain before the query, so an id from another project is rejected as
not-found instead of leaking data. The repository applies each evidence filter
as an ``EXISTS`` subquery (not a join) so a candidate with several matching
evidence rows is returned once and the total count stays consistent.

Evidence summaries are loaded with one batched query per page (link + evidence
+ chapter title + revision number), so the query count does not grow with the
number of candidates. Only the evidence ``quote`` excerpt is returned -- never
the chapter body.
"""

from datetime import datetime
from enum import Enum
from typing import Dict, Generic, List, Optional, TypeVar

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelEvidenceNotFoundException,
    NovelProjectNotFoundException,
    NovelRevisionNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    KnowledgeReviewStatus,
    NovelEntityAliasEvidence,
    NovelEntityEvidence,
    NovelRelationshipEvidence,
)
from aperag.service.novel_evidence_service import NovelEvidenceService

#: Upper bound on ``page_size``; keeps a single query bounded.
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 20


class CandidateType(str, Enum):
    """The three knowledge candidate kinds this service can list."""

    ENTITY = "entity"
    ALIAS = "alias"
    RELATIONSHIP = "relationship"


def _enum_value(value):
    return getattr(value, "value", value)


# --------------------------------------------------------------------------- #
# Result models
# --------------------------------------------------------------------------- #
class EvidenceSummary(BaseModel):
    """Minimal, review-oriented projection of one evidence row.

    Deliberately excludes the chapter body: ``quote`` is the stored evidence
    excerpt (with its span), which is what a reviewer needs.
    """

    evidence_id: str
    chapter_id: Optional[str] = None
    chapter_title: Optional[str] = None
    revision_id: Optional[str] = None
    revision_number: Optional[int] = None
    evidence_type: str
    analysis_source: str
    link_type: str
    quote: Optional[str] = None
    span_start: Optional[int] = None
    span_end: Optional[int] = None
    validity_status: str


class CandidateItem(BaseModel):
    """Fields shared by all candidate kinds."""

    candidate_type: str
    id: str
    review_status: str
    row_version: int
    gmt_created: datetime
    evidence_count: int = 0
    evidence: List[EvidenceSummary] = Field(default_factory=list)


class EntityCandidateItem(CandidateItem):
    candidate_type: str = CandidateType.ENTITY.value
    name: str
    entity_type: str
    description: Optional[str] = None
    confidence: Optional[float] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_note: Optional[str] = None


class AliasCandidateItem(CandidateItem):
    candidate_type: str = CandidateType.ALIAS.value
    entity_id: str
    entity_name: Optional[str] = None
    alias_text: str
    alias_type: str
    description: Optional[str] = None
    context_hint: Optional[str] = None
    state: str


class RelationshipCandidateItem(CandidateItem):
    candidate_type: str = CandidateType.RELATIONSHIP.value
    relationship_type: str
    source_entity_id: str
    source_entity_name: Optional[str] = None
    target_entity_id: str
    target_entity_name: Optional[str] = None
    is_directed: bool
    description: Optional[str] = None
    confidence: Optional[float] = None
    state: str
    narrative_from_chapter_id: Optional[str] = None
    narrative_from_revision_id: Optional[str] = None


T = TypeVar("T")


class CandidateQueryResult(BaseModel, Generic[T]):
    """Uniform paginated envelope shared by all three candidate kinds."""

    candidate_type: CandidateType
    review_status: Optional[str] = None
    items: List[T]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class NovelKnowledgeCandidateQueryService:
    """Project-scoped, paginated candidate queries."""

    def __init__(self, session: AsyncSession = None):
        self._session = session
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    async def list_entity_candidates(
        self,
        project_id: str,
        user_id: str,
        *,
        review_status=None,
        chapter_id: Optional[str] = None,
        revision_id: Optional[str] = None,
        evidence_id: Optional[str] = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> CandidateQueryResult[EntityCandidateItem]:
        """List entity candidates of ``project_id`` visible to ``user_id``."""
        status, page, page_size = await self._prepare(
            project_id, user_id, review_status, chapter_id, revision_id, evidence_id, page, page_size
        )
        entities, total = await self.db_ops.query_novel_entity_candidates(
            project_id,
            review_status=status,
            evidence_id=evidence_id,
            chapter_id=chapter_id,
            revision_id=revision_id,
            page=page,
            page_size=page_size,
        )
        summaries = await self._evidence_summaries(project_id, NovelEntityEvidence, [entity.id for entity in entities])
        items = [
            EntityCandidateItem(
                id=entity.id,
                review_status=_enum_value(entity.review_status),
                row_version=entity.row_version,
                gmt_created=entity.gmt_created,
                name=entity.name,
                entity_type=_enum_value(entity.entity_type),
                description=entity.description,
                confidence=entity.confidence,
                reviewed_by=entity.reviewed_by,
                reviewed_at=entity.reviewed_at,
                review_note=entity.review_note,
                evidence_count=len(summaries.get(entity.id, [])),
                evidence=summaries.get(entity.id, []),
            )
            for entity in entities
        ]
        return self._result(CandidateType.ENTITY, status, items, total, page, page_size)

    async def list_alias_candidates(
        self,
        project_id: str,
        user_id: str,
        *,
        review_status=None,
        chapter_id: Optional[str] = None,
        revision_id: Optional[str] = None,
        evidence_id: Optional[str] = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> CandidateQueryResult[AliasCandidateItem]:
        """List alias candidates of ``project_id`` visible to ``user_id``."""
        status, page, page_size = await self._prepare(
            project_id, user_id, review_status, chapter_id, revision_id, evidence_id, page, page_size
        )
        aliases, total = await self.db_ops.query_novel_entity_alias_candidates(
            project_id,
            review_status=status,
            evidence_id=evidence_id,
            chapter_id=chapter_id,
            revision_id=revision_id,
            page=page,
            page_size=page_size,
        )
        summaries = await self._evidence_summaries(
            project_id, NovelEntityAliasEvidence, [alias.id for alias in aliases]
        )
        entity_names = await self._entity_names(project_id, [alias.entity_id for alias in aliases])
        items = [
            AliasCandidateItem(
                id=alias.id,
                review_status=_enum_value(alias.review_status),
                row_version=alias.row_version,
                gmt_created=alias.gmt_created,
                entity_id=alias.entity_id,
                entity_name=entity_names.get(alias.entity_id),
                alias_text=alias.alias_text,
                alias_type=_enum_value(alias.alias_type),
                description=alias.description,
                context_hint=alias.context_hint,
                state=_enum_value(alias.state),
                evidence_count=len(summaries.get(alias.id, [])),
                evidence=summaries.get(alias.id, []),
            )
            for alias in aliases
        ]
        return self._result(CandidateType.ALIAS, status, items, total, page, page_size)

    async def list_relationship_candidates(
        self,
        project_id: str,
        user_id: str,
        *,
        review_status=None,
        chapter_id: Optional[str] = None,
        revision_id: Optional[str] = None,
        evidence_id: Optional[str] = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> CandidateQueryResult[RelationshipCandidateItem]:
        """List relationship candidates of ``project_id`` visible to ``user_id``."""
        status, page, page_size = await self._prepare(
            project_id, user_id, review_status, chapter_id, revision_id, evidence_id, page, page_size
        )
        relationships, total = await self.db_ops.query_novel_relationship_candidates(
            project_id,
            review_status=status,
            evidence_id=evidence_id,
            chapter_id=chapter_id,
            revision_id=revision_id,
            page=page,
            page_size=page_size,
        )
        summaries = await self._evidence_summaries(
            project_id, NovelRelationshipEvidence, [item.id for item in relationships]
        )
        endpoint_ids = set()
        for relationship in relationships:
            endpoint_ids.add(relationship.source_entity_id)
            endpoint_ids.add(relationship.target_entity_id)
        endpoint_names = await self._entity_names(project_id, list(endpoint_ids))
        items = [
            RelationshipCandidateItem(
                id=relationship.id,
                review_status=_enum_value(relationship.review_status),
                row_version=relationship.row_version,
                gmt_created=relationship.gmt_created,
                relationship_type=relationship.relationship_type,
                source_entity_id=relationship.source_entity_id,
                source_entity_name=endpoint_names.get(relationship.source_entity_id),
                target_entity_id=relationship.target_entity_id,
                target_entity_name=endpoint_names.get(relationship.target_entity_id),
                is_directed=relationship.is_directed,
                description=relationship.description,
                confidence=relationship.confidence,
                state=_enum_value(relationship.state),
                narrative_from_chapter_id=relationship.narrative_from_chapter_id,
                narrative_from_revision_id=relationship.narrative_from_revision_id,
                evidence_count=len(summaries.get(relationship.id, [])),
                evidence=summaries.get(relationship.id, []),
            )
            for relationship in relationships
        ]
        return self._result(CandidateType.RELATIONSHIP, status, items, total, page, page_size)

    # ------------------------------------------------------------------ #
    # Validation & helpers
    # ------------------------------------------------------------------ #
    async def _prepare(
        self,
        project_id: str,
        user_id: str,
        review_status,
        chapter_id: Optional[str],
        revision_id: Optional[str],
        evidence_id: Optional[str],
        page: int,
        page_size: int,
    ):
        """Validate ownership, filters and pagination before querying."""
        status = self._coerce_review_status(review_status)
        page, page_size = self._validate_pagination(page, page_size)

        # Ownership is always resolved from the caller's identity, never from
        # the body/project_id alone.
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

        if chapter_id is not None:
            chapter = await self.db_ops.get_novel_chapter(chapter_id, project_id)
            if chapter is None:
                raise NovelChapterNotFoundException(chapter_id)

        if revision_id is not None:
            revision = await self.db_ops.get_chapter_revision(revision_id)
            if revision is None:
                raise NovelRevisionNotFoundException(revision_id)
            if chapter_id is not None:
                if revision.chapter_id != chapter_id:
                    raise NovelRevisionNotFoundException(revision_id)
            else:
                owning_chapter = await self.db_ops.get_novel_chapter(revision.chapter_id, project_id)
                if owning_chapter is None:
                    raise NovelRevisionNotFoundException(revision_id)

        if evidence_id is not None:
            evidence = await NovelEvidenceService(session=self._session).get_evidence(evidence_id, user_id)
            # get_evidence is scoped by the evidence's own project; reject a
            # valid id that belongs to a different project explicitly.
            if evidence.project_id != project_id:
                raise NovelEvidenceNotFoundException(evidence_id)

        return status, page, page_size

    @staticmethod
    def _coerce_review_status(review_status) -> Optional[KnowledgeReviewStatus]:
        if review_status is None:
            return None
        if isinstance(review_status, KnowledgeReviewStatus):
            return review_status
        if isinstance(review_status, str):
            try:
                return KnowledgeReviewStatus(review_status.strip().upper())
            except ValueError as exc:
                raise ValidationException("invalid review_status", {"review_status": review_status}) from exc
        raise ValidationException("invalid review_status", {"review_status": str(review_status)})

    @staticmethod
    def _validate_pagination(page: int, page_size: int):
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValidationException("page must be a positive integer", {"page": page})
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise ValidationException("page_size must be a positive integer", {"page_size": page_size})
        if page_size > MAX_PAGE_SIZE:
            raise ValidationException("page_size exceeds the maximum", {"page_size": page_size, "max": MAX_PAGE_SIZE})
        return page, page_size

    async def _evidence_summaries(self, project_id: str, link_model, target_ids: List[str]):
        rows = await self.db_ops.list_novel_candidate_evidence_summaries(project_id, link_model, target_ids)
        grouped: Dict[str, List[EvidenceSummary]] = {}
        for row in rows:
            grouped.setdefault(row["target_id"], []).append(
                EvidenceSummary(
                    evidence_id=row["evidence_id"],
                    chapter_id=row["chapter_id"],
                    chapter_title=row["chapter_title"],
                    revision_id=row["revision_id"],
                    revision_number=row["revision_number"],
                    evidence_type=_enum_value(row["evidence_type"]),
                    analysis_source=_enum_value(row["analysis_source"]),
                    link_type=_enum_value(row["link_type"]),
                    quote=row["quote"],
                    span_start=row["span_start"],
                    span_end=row["span_end"],
                    validity_status=_enum_value(row["validity_status"]),
                )
            )
        return grouped

    async def _entity_names(self, project_id: str, entity_ids: List[str]) -> Dict[str, str]:
        entities = await self.db_ops.list_novel_entities_by_ids(project_id, entity_ids)
        return {entity.id: entity.name for entity in entities}

    @staticmethod
    def _result(
        candidate_type: CandidateType,
        status: Optional[KnowledgeReviewStatus],
        items,
        total: int,
        page: int,
        page_size: int,
    ):
        total_pages = (total + page_size - 1) // page_size if total > 0 else 1
        return CandidateQueryResult(
            candidate_type=candidate_type,
            review_status=_enum_value(status),
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
            has_next=page < total_pages,
            has_prev=page > 1,
        )


novel_knowledge_candidate_query_service = NovelKnowledgeCandidateQueryService()
