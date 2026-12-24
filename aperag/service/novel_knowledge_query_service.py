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

"""Formal (confirmed) novel knowledge reads and governance (M2.7.4).

The candidate query service answers "what should a human review"; this service
answers "what is currently true in the project" and owns the governance-facing
actions that wrap the existing services:

- formal entity list / detail (confirmed, live, non-merged, valid evidence);
- formal relationship list;
- entity merge (delegated to :class:`NovelEntityMergeService` — no merge logic
  is reimplemented here, only the identity/version pre-checks the API needs);
- merge-history and review-log reads (append-only audit trails);
- conservative duplicate suggestions (name / alias matches only, never an
  automatic merge).

No method in this module writes knowledge directly, and no method accepts a
client-supplied reviewer identity: the acting user always comes from auth.
"""

import logging
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelEntityMergeConflictException,
    NovelEntityNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    KnowledgeReviewStatus,
    NovelEntityAliasEvidence,
    NovelEntityEvidence,
    NovelEntityType,
    NovelRelationshipEvidence,
    ReviewLogDecision,
)
from aperag.novel.repositories import FORMAL_ENTITY_SORTS
from aperag.service.novel_entity_merge_service import NovelEntityMergeService
from aperag.service.novel_knowledge_candidate_query_service import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    EvidenceSummary,
)

logger = logging.getLogger(__name__)

#: Evidence rows returned by the entity detail endpoint (bounded response).
MAX_DETAIL_EVIDENCE = 50
#: Merge-log rows inlined into the entity detail.
DETAIL_MERGE_HISTORY_LIMIT = 20
#: Alias / relationship rows inlined into the entity detail.
DETAIL_RELATION_LIMIT = 200

DEFAULT_DUPLICATE_LIMIT = 50
MAX_DUPLICATE_LIMIT = 100

MAX_KEYWORD_LENGTH = 128


def _enum_value(value):
    return getattr(value, "value", value)


def _pagination(page: int, page_size: int, total: int) -> Dict[str, object]:
    total_pages = (total + page_size - 1) // page_size if total > 0 else 1
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "has_next": page < total_pages,
        "has_prev": page > 1,
    }


# --------------------------------------------------------------------------- #
# Result models (stable contract for the future knowledge UI)
# --------------------------------------------------------------------------- #
class FormalEntityItem(BaseModel):
    """One confirmed, currently valid entity."""

    id: str
    name: str
    entity_type: str
    description: Optional[str] = None
    confidence: Optional[float] = None
    alias_count: int = 0
    relationship_count: int = 0
    evidence_count: int = 0
    first_appearance_chapter_id: Optional[str] = None
    last_appearance_chapter_id: Optional[str] = None
    row_version: int
    gmt_created: datetime
    gmt_updated: datetime


class FormalAliasItem(BaseModel):
    id: str
    entity_id: str
    alias_text: str
    alias_type: str
    description: Optional[str] = None
    narrative_from_chapter_id: Optional[str] = None
    evidence_count: int = 0
    row_version: int


class FormalRelationshipItem(BaseModel):
    id: str
    relationship_type: str
    source_entity_id: str
    source_entity_name: Optional[str] = None
    target_entity_id: str
    target_entity_name: Optional[str] = None
    is_directed: bool
    description: Optional[str] = None
    confidence: Optional[float] = None
    narrative_from_chapter_id: Optional[str] = None
    narrative_from_revision_id: Optional[str] = None
    evidence_count: int = 0
    row_version: int


class MergeHistoryItem(BaseModel):
    """One append-only merge log row (never derived from current entity state)."""

    id: str
    source_entity_id: str
    target_entity_id: str
    merge_type: str
    reason: Optional[str] = None
    operated_by: Optional[str] = None
    gmt_created: datetime


class FormalEntityDetail(BaseModel):
    entity: FormalEntityItem
    aliases: List[FormalAliasItem] = Field(default_factory=list)
    relationships: List[FormalRelationshipItem] = Field(default_factory=list)
    evidence: List[EvidenceSummary] = Field(default_factory=list)
    evidence_truncated: bool = False
    first_appearance_chapter_title: Optional[str] = None
    last_appearance_chapter_title: Optional[str] = None
    merge_history: List[MergeHistoryItem] = Field(default_factory=list)


class FormalEntityListResult(BaseModel):
    items: List[FormalEntityItem]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class FormalRelationshipListResult(BaseModel):
    items: List[FormalRelationshipItem]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class MergeHistoryResult(BaseModel):
    items: List[MergeHistoryItem]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class EntityMergeResult(BaseModel):
    source_entity_id: str
    target_entity_id: str
    merge_log_id: str
    merge_type: str
    reason: Optional[str] = None
    operated_by: Optional[str] = None
    gmt_created: datetime
    already_merged: bool = False
    source_status: str
    target_status: str
    stats: Dict[str, int] = Field(default_factory=dict)


class DuplicateSuggestionItem(BaseModel):
    """One suggested pair; ``source``/``target`` order is stable (by entity id)."""

    source_entity_id: str
    source_entity_name: str
    source_entity_type: str
    target_entity_id: str
    target_entity_name: str
    target_entity_type: str
    reasons: List[str] = Field(default_factory=list)
    matched_alias_texts: List[str] = Field(default_factory=list)


class DuplicateSuggestionResult(BaseModel):
    items: List[DuplicateSuggestionItem]
    total: int
    returned: int
    truncated: bool
    limit: int


class ReviewLogItem(BaseModel):
    """Snapshot-based review history row (independent of current object state)."""

    id: str
    project_id: str
    entity_id: Optional[str] = None
    alias_id: Optional[str] = None
    relationship_id: Optional[str] = None
    decision: str
    before_snapshot: Optional[Dict[str, object]] = None
    after_snapshot: Optional[Dict[str, object]] = None
    row_version_before: int
    row_version_after: int
    reviewed_by: Optional[str] = None
    reviewed_at: datetime
    note: Optional[str] = None
    gmt_created: datetime


class ReviewLogListResult(BaseModel):
    items: List[ReviewLogItem]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class NovelKnowledgeQueryService:
    """Project-scoped formal knowledge reads and governance wrappers."""

    def __init__(self, session: AsyncSession = None):
        self._session = session
        self.db_ops = async_db_ops if session is None else AsyncDatabaseOps(session)

    # ------------------------------------------------------------------ #
    # Formal entity list / detail
    # ------------------------------------------------------------------ #
    async def list_entities(
        self,
        project_id: str,
        user_id: str,
        *,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        entity_type: Optional[str] = None,
        keyword: Optional[str] = None,
        chapter_id: Optional[str] = None,
        sort: str = "name_asc",
    ) -> FormalEntityListResult:
        await self._ensure_owner(project_id, user_id)
        page, page_size = self._validate_pagination(page, page_size)
        entity_type_value = self._coerce_entity_type(entity_type)
        if sort not in FORMAL_ENTITY_SORTS:
            raise ValidationException("invalid sort", {"sort": sort, "supported": list(FORMAL_ENTITY_SORTS)})
        keyword_value = self._normalize_keyword(keyword)
        if chapter_id is not None:
            await self._require_chapter(project_id, chapter_id)

        entities, total = await self.db_ops.query_novel_formal_entities(
            project_id,
            entity_type=entity_type_value,
            keyword=keyword_value,
            chapter_id=chapter_id,
            sort=sort,
            page=page,
            page_size=page_size,
        )
        stats = await self.db_ops.count_novel_formal_entity_stats(project_id, [entity.id for entity in entities])
        items = [self._entity_item(entity, stats.get(entity.id, {})) for entity in entities]
        return FormalEntityListResult(items=items, **_pagination(page, page_size, total))

    async def get_entity_detail(self, project_id: str, entity_id: str, user_id: str) -> FormalEntityDetail:
        await self._ensure_owner(project_id, user_id)
        entity = await self.db_ops.get_novel_formal_entity(project_id, entity_id)
        if entity is None:
            # Missing, candidate, rejected, merged, soft-deleted and foreign
            # entities are indistinguishable on purpose.
            raise NovelEntityNotFoundException(entity_id)

        stats = await self.db_ops.count_novel_formal_entity_stats(project_id, [entity.id])
        aliases = await self.db_ops.list_novel_formal_aliases_for_entities(
            project_id, [entity.id], limit=DETAIL_RELATION_LIMIT
        )
        relationships = await self.db_ops.list_novel_formal_relationships_for_entities(
            project_id, [entity.id], limit=DETAIL_RELATION_LIMIT
        )

        alias_summaries = await self._evidence_map(project_id, "alias", [alias.id for alias in aliases])
        relationship_summaries = await self._evidence_map(
            project_id, "relationship", [item.id for item in relationships]
        )
        entity_evidence = await self._evidence_map(project_id, "entity", [entity.id])

        endpoint_ids = set()
        for item in relationships:
            endpoint_ids.add(item.source_entity_id)
            endpoint_ids.add(item.target_entity_id)
        endpoints = await self.db_ops.list_novel_entities_by_ids(project_id, list(endpoint_ids))
        endpoint_names = {row.id: row.name for row in endpoints}

        evidence = entity_evidence.get(entity.id, [])
        evidence_truncated = len(evidence) > MAX_DETAIL_EVIDENCE
        merge_logs, _merge_total = await self.db_ops.query_novel_merge_logs_for_entity(
            project_id, entity.id, page=1, page_size=DETAIL_MERGE_HISTORY_LIMIT
        )

        return FormalEntityDetail(
            entity=self._entity_item(entity, stats.get(entity.id, {})),
            aliases=[
                FormalAliasItem(
                    id=alias.id,
                    entity_id=alias.entity_id,
                    alias_text=alias.alias_text,
                    alias_type=_enum_value(alias.alias_type),
                    description=alias.description,
                    narrative_from_chapter_id=alias.narrative_from_chapter_id,
                    evidence_count=len(alias_summaries.get(alias.id, [])),
                    row_version=alias.row_version,
                )
                for alias in aliases
            ],
            relationships=[
                self._relationship_item(
                    item,
                    endpoint_names,
                    len(relationship_summaries.get(item.id, [])),
                )
                for item in relationships
            ],
            evidence=evidence[:MAX_DETAIL_EVIDENCE],
            evidence_truncated=evidence_truncated,
            first_appearance_chapter_title=await self._chapter_title(project_id, entity.first_appearance_chapter_id),
            last_appearance_chapter_title=await self._chapter_title(project_id, entity.last_appearance_chapter_id),
            merge_history=[self._merge_history_item(log) for log in merge_logs],
        )

    # ------------------------------------------------------------------ #
    # Formal relationships
    # ------------------------------------------------------------------ #
    async def list_relationships(
        self,
        project_id: str,
        user_id: str,
        *,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        entity_id: Optional[str] = None,
        relationship_type: Optional[str] = None,
        chapter_id: Optional[str] = None,
    ) -> FormalRelationshipListResult:
        await self._ensure_owner(project_id, user_id)
        page, page_size = self._validate_pagination(page, page_size)
        if chapter_id is not None:
            await self._require_chapter(project_id, chapter_id)
        if relationship_type is not None:
            relationship_type = relationship_type.strip()
            if not relationship_type or len(relationship_type) > 128:
                raise ValidationException("invalid relationship_type", {"relationship_type": relationship_type})
        if entity_id is not None:
            # Scope check only: candidate / merged entities are allowed as a
            # filter value (they simply yield no formal relationship).
            entity = await self.db_ops.get_novel_entity(entity_id, project_id)
            if entity is None:
                raise NovelEntityNotFoundException(entity_id)

        relationships, total = await self.db_ops.query_novel_formal_relationships(
            project_id,
            entity_id=entity_id,
            relationship_type=relationship_type,
            chapter_id=chapter_id,
            page=page,
            page_size=page_size,
        )
        summaries = await self._evidence_map(project_id, "relationship", [item.id for item in relationships])
        endpoint_ids = set()
        for item in relationships:
            endpoint_ids.add(item.source_entity_id)
            endpoint_ids.add(item.target_entity_id)
        endpoints = await self.db_ops.list_novel_entities_by_ids(project_id, list(endpoint_ids))
        endpoint_names = {row.id: row.name for row in endpoints}
        items = [
            self._relationship_item(item, endpoint_names, len(summaries.get(item.id, []))) for item in relationships
        ]
        return FormalRelationshipListResult(items=items, **_pagination(page, page_size, total))

    # ------------------------------------------------------------------ #
    # Governance: merge
    # ------------------------------------------------------------------ #
    async def merge_entities(
        self,
        project_id: str,
        user_id: str,
        source_entity_id: str,
        target_entity_id: str,
        *,
        note: Optional[str] = None,
        expected_source_version: Optional[int] = None,
        expected_target_version: Optional[int] = None,
    ) -> EntityMergeResult:
        """Merge two confirmed entities through the existing merge service.

        Only identity/version pre-checks live here; the type check, self-merge
        check, cycle/chain guard, row locks and evidence migration are the
        existing :class:`NovelEntityMergeService` behaviour.
        """
        await self._ensure_owner(project_id, user_id)
        if source_entity_id == target_entity_id:
            raise NovelInvalidOperationException(
                "an entity cannot be merged into itself", {"entity_id": source_entity_id}
            )
        source = await self.db_ops.get_novel_entity(source_entity_id, project_id)
        if source is None:
            raise NovelEntityNotFoundException(source_entity_id)
        target = await self.db_ops.get_novel_entity(target_entity_id, project_id)
        if target is None:
            raise NovelEntityNotFoundException(target_entity_id)

        self._require_mergeable(source, "source")
        self._require_mergeable(target, "target")
        self._require_expected_version(source, expected_source_version, "source")
        self._require_expected_version(target, expected_target_version, "target")

        outcome = await NovelEntityMergeService(session=self._session).merge_entities(
            project_id, user_id, source.id, target.id, reason=note
        )
        return EntityMergeResult(
            source_entity_id=outcome.source_entity.id,
            target_entity_id=outcome.target_entity.id,
            merge_log_id=outcome.merge_log.id,
            merge_type=_enum_value(outcome.merge_log.merge_type),
            reason=outcome.merge_log.reason,
            operated_by=outcome.merge_log.operated_by,
            gmt_created=outcome.merge_log.gmt_created,
            already_merged=outcome.already_merged,
            source_status=_enum_value(outcome.source_entity.review_status),
            target_status=_enum_value(outcome.target_entity.review_status),
            stats=outcome.stats,
        )

    async def list_merge_history(
        self,
        project_id: str,
        entity_id: str,
        user_id: str,
        *,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> MergeHistoryResult:
        await self._ensure_owner(project_id, user_id)
        page, page_size = self._validate_pagination(page, page_size)
        # A merged (source) entity must stay traceable, so unlike the formal
        # reads this only requires the row to exist in the project.
        entity = await self.db_ops.get_novel_entity(entity_id, project_id)
        if entity is None:
            raise NovelEntityNotFoundException(entity_id)
        logs, total = await self.db_ops.query_novel_merge_logs_for_entity(
            project_id, entity_id, page=page, page_size=page_size
        )
        return MergeHistoryResult(
            items=[self._merge_history_item(log) for log in logs],
            **_pagination(page, page_size, total),
        )

    # ------------------------------------------------------------------ #
    # Governance: duplicate suggestions
    # ------------------------------------------------------------------ #
    async def list_duplicate_suggestions(
        self,
        project_id: str,
        user_id: str,
        *,
        limit: Optional[int] = None,
    ) -> DuplicateSuggestionResult:
        """Conservative pairs: same normalized name, or alias == another name.

        Suggestions are computed on the fly (nothing is persisted), only for
        confirmed/live/non-merged entities with valid evidence, and never merge
        anything. Same name is *not* identity — the result is for human review.
        """
        await self._ensure_owner(project_id, user_id)
        bounded_limit = self._normalize_duplicate_limit(limit)

        same_name_rows = await self.db_ops.query_novel_duplicate_name_groups(project_id, limit=bounded_limit + 1)
        alias_rows = await self.db_ops.query_novel_name_alias_matches(project_id, limit=bounded_limit + 1)

        entities: Dict[str, Tuple[str, str]] = {}
        reasons: Dict[Tuple[str, str], set] = {}
        aliases: Dict[Tuple[str, str], set] = {}

        def _add_pair(left: Dict[str, object], right: Dict[str, object], reason: str, alias_text=None):
            left_id, right_id = left["id"], right["id"]
            if left_id == right_id:
                return
            entities[left_id] = (left["name"], left["type"])
            entities[right_id] = (right["name"], right["type"])
            pair = tuple(sorted((left_id, right_id)))
            reasons.setdefault(pair, set()).add(reason)
            if alias_text:
                aliases.setdefault(pair, set()).add(alias_text)

        for row in same_name_rows:
            _add_pair(
                {"id": row["left_id"], "name": row["left_name"], "type": _enum_value(row["left_type"])},
                {"id": row["right_id"], "name": row["right_name"], "type": _enum_value(row["right_type"])},
                "same_name",
            )
        for row in alias_rows:
            _add_pair(
                {"id": row["left_id"], "name": row["left_name"], "type": _enum_value(row["left_type"])},
                {"id": row["right_id"], "name": row["right_name"], "type": _enum_value(row["right_type"])},
                "alias_matches_name",
                row["alias_text"],
            )

        ordered = sorted(reasons.keys(), key=lambda pair: (entities[pair[0]][0], pair[0], pair[1]))
        truncated = len(ordered) > bounded_limit
        items = [
            DuplicateSuggestionItem(
                source_entity_id=pair[0],
                source_entity_name=entities[pair[0]][0],
                source_entity_type=entities[pair[0]][1],
                target_entity_id=pair[1],
                target_entity_name=entities[pair[1]][0],
                target_entity_type=entities[pair[1]][1],
                reasons=sorted(reasons[pair]),
                matched_alias_texts=sorted(aliases.get(pair, set())),
            )
            for pair in ordered[:bounded_limit]
        ]
        return DuplicateSuggestionResult(
            items=items,
            total=len(ordered),
            returned=len(items),
            truncated=truncated,
            limit=bounded_limit,
        )

    # ------------------------------------------------------------------ #
    # Governance: review history
    # ------------------------------------------------------------------ #
    async def list_review_logs(
        self,
        project_id: str,
        user_id: str,
        *,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        entity_id: Optional[str] = None,
        alias_id: Optional[str] = None,
        relationship_id: Optional[str] = None,
        decision: Optional[str] = None,
        reviewer_id: Optional[str] = None,
        reviewed_from: Optional[datetime] = None,
        reviewed_to: Optional[datetime] = None,
    ) -> ReviewLogListResult:
        """Read the append-only review log; the log — not current state — is the truth."""
        await self._ensure_owner(project_id, user_id)
        page, page_size = self._validate_pagination(page, page_size)
        decision_value = self._coerce_decision(decision)
        if reviewed_from is not None and reviewed_to is not None and reviewed_from > reviewed_to:
            raise ValidationException(
                "reviewed_from must not be after reviewed_to",
                {"reviewed_from": reviewed_from.isoformat(), "reviewed_to": reviewed_to.isoformat()},
            )

        logs, total = await self.db_ops.query_novel_review_logs(
            project_id,
            entity_id=entity_id,
            alias_id=alias_id,
            relationship_id=relationship_id,
            decision=decision_value,
            reviewer_id=reviewer_id,
            reviewed_from=reviewed_from,
            reviewed_to=reviewed_to,
            page=page,
            page_size=page_size,
        )
        items = [
            ReviewLogItem(
                id=log.id,
                project_id=log.project_id,
                entity_id=log.entity_id,
                alias_id=log.alias_id,
                relationship_id=log.relationship_id,
                decision=_enum_value(log.decision),
                before_snapshot=log.before_snapshot,
                after_snapshot=log.after_snapshot,
                row_version_before=log.row_version_before,
                row_version_after=log.row_version_after,
                reviewed_by=log.reviewed_by,
                reviewed_at=log.reviewed_at,
                note=log.note,
                gmt_created=log.gmt_created,
            )
            for log in logs
        ]
        return ReviewLogListResult(items=items, **_pagination(page, page_size, total))

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    async def _ensure_owner(self, project_id: str, user_id: str) -> None:
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

    async def _require_chapter(self, project_id: str, chapter_id: str) -> None:
        chapter = await self.db_ops.get_novel_chapter(chapter_id, project_id)
        if chapter is None:
            raise NovelChapterNotFoundException(chapter_id)

    async def _chapter_title(self, project_id: str, chapter_id: Optional[str]) -> Optional[str]:
        if not chapter_id:
            return None
        chapter = await self.db_ops.get_novel_chapter(chapter_id, project_id)
        return chapter.title if chapter is not None else None

    async def _evidence_map(self, project_id: str, kind: str, target_ids: List[str]):
        link_model = {
            "entity": NovelEntityEvidence,
            "alias": NovelEntityAliasEvidence,
            "relationship": NovelRelationshipEvidence,
        }[kind]
        rows = await self.db_ops.list_novel_candidate_evidence_summaries(
            project_id, link_model, target_ids, valid_only=True
        )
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

    @staticmethod
    def _entity_item(entity, stats: Dict[str, int]) -> FormalEntityItem:
        return FormalEntityItem(
            id=entity.id,
            name=entity.name,
            entity_type=_enum_value(entity.entity_type),
            description=entity.description,
            confidence=float(entity.confidence) if entity.confidence is not None else None,
            alias_count=int(stats.get("alias_count", 0)),
            relationship_count=int(stats.get("relationship_count", 0)),
            evidence_count=int(stats.get("evidence_count", 0)),
            first_appearance_chapter_id=entity.first_appearance_chapter_id,
            last_appearance_chapter_id=entity.last_appearance_chapter_id,
            row_version=entity.row_version,
            gmt_created=entity.gmt_created,
            gmt_updated=entity.gmt_updated,
        )

    @staticmethod
    def _relationship_item(relationship, endpoint_names: Dict[str, str], evidence_count: int):
        return FormalRelationshipItem(
            id=relationship.id,
            relationship_type=relationship.relationship_type,
            source_entity_id=relationship.source_entity_id,
            source_entity_name=endpoint_names.get(relationship.source_entity_id),
            target_entity_id=relationship.target_entity_id,
            target_entity_name=endpoint_names.get(relationship.target_entity_id),
            is_directed=relationship.is_directed,
            description=relationship.description,
            confidence=float(relationship.confidence) if relationship.confidence is not None else None,
            narrative_from_chapter_id=relationship.narrative_from_chapter_id,
            narrative_from_revision_id=relationship.narrative_from_revision_id,
            evidence_count=evidence_count,
            row_version=relationship.row_version,
        )

    @staticmethod
    def _merge_history_item(log) -> MergeHistoryItem:
        return MergeHistoryItem(
            id=log.id,
            source_entity_id=log.source_entity_id,
            target_entity_id=log.target_entity_id,
            merge_type=_enum_value(log.merge_type),
            reason=log.reason,
            operated_by=log.operated_by,
            gmt_created=log.gmt_created,
        )

    @staticmethod
    def _require_mergeable(entity, side: str) -> None:
        if entity.review_status != KnowledgeReviewStatus.CONFIRMED:
            raise NovelInvalidOperationException(
                f"only confirmed entities can be merged ({side} entity is {_enum_value(entity.review_status)})",
                {"side": side, "entity_id": entity.id, "review_status": _enum_value(entity.review_status)},
            )
        if entity.merged_into_entity_id is not None or entity.gmt_deleted is not None:
            raise NovelInvalidOperationException(
                f"the {side} entity is not an active entity",
                {"side": side, "entity_id": entity.id},
            )

    @staticmethod
    def _require_expected_version(entity, expected: Optional[int], side: str) -> None:
        if expected is None:
            return
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 1:
            raise ValidationException(f"invalid expected_{side}_version", {f"expected_{side}_version": expected})
        if entity.row_version != expected:
            raise NovelEntityMergeConflictException(
                f"{side} entity version conflict",
                {"side": side, "entity_id": entity.id, "expected": expected, "actual": entity.row_version},
            )

    @staticmethod
    def _coerce_entity_type(entity_type: Optional[str]):
        if entity_type is None:
            return None
        if isinstance(entity_type, NovelEntityType):
            return entity_type
        if isinstance(entity_type, str):
            try:
                return NovelEntityType(entity_type.strip().upper())
            except ValueError as exc:
                raise ValidationException("invalid entity_type", {"entity_type": entity_type}) from exc
        raise ValidationException("invalid entity_type", {"entity_type": str(entity_type)})

    @staticmethod
    def _coerce_decision(decision: Optional[str]):
        if decision is None:
            return None
        if isinstance(decision, ReviewLogDecision):
            return decision
        if isinstance(decision, str):
            try:
                return ReviewLogDecision(decision.strip().upper())
            except ValueError as exc:
                raise ValidationException("invalid decision", {"decision": decision}) from exc
        raise ValidationException("invalid decision", {"decision": str(decision)})

    @staticmethod
    def _normalize_keyword(keyword: Optional[str]) -> Optional[str]:
        if keyword is None:
            return None
        normalized = keyword.strip()
        if not normalized:
            return None
        if len(normalized) > MAX_KEYWORD_LENGTH:
            raise ValidationException(
                "keyword is too long", {"max_length": MAX_KEYWORD_LENGTH, "length": len(normalized)}
            )
        return normalized

    @staticmethod
    def _normalize_duplicate_limit(limit: Optional[int]) -> int:
        if limit is None:
            return DEFAULT_DUPLICATE_LIMIT
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValidationException("limit must be a positive integer", {"limit": limit})
        if limit > MAX_DUPLICATE_LIMIT:
            raise ValidationException("limit exceeds the maximum", {"limit": limit, "max": MAX_DUPLICATE_LIMIT})
        return limit

    @staticmethod
    def _validate_pagination(page: int, page_size: int):
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValidationException("page must be a positive integer", {"page": page})
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise ValidationException("page_size must be a positive integer", {"page_size": page_size})
        if page_size > MAX_PAGE_SIZE:
            raise ValidationException("page_size exceeds the maximum", {"page_size": page_size, "max": MAX_PAGE_SIZE})
        return page, page_size


novel_knowledge_query_service = NovelKnowledgeQueryService()
