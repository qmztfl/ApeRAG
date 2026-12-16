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

"""Business service for novel relationship assertions (M2.3.2).

Reuses the M2.3.1 repository layer. The deterministic ``assertion_key``
(§3.3), computed by :func:`build_relationship_assertion_key`, is the DB-level
idempotency key; the partial unique index is the final arbiter.

Key rules:

- both endpoints must exist in the *same* project and not be soft-deleted; self
  relationships are rejected;
- identical assertions are reused, never duplicated;
- replacing an assertion is a single atomic write via
  ``create_relationship_superseding_atomic`` (never "create then update"); the
  superseded row is retained with ``state = SUPERSEDED``.
"""

import logging
from typing import Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelEntityNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelRelationshipNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    AnalysisSource,
    AssertionKind,
    AssertionState,
    KnowledgeReviewStatus,
    NovelRelationship,
)
from aperag.novel.knowledge_resolution import build_relationship_assertion_key, normalize_story_time

logger = logging.getLogger(__name__)


def _validate_review_status(review_status) -> None:
    if not isinstance(review_status, KnowledgeReviewStatus):
        raise ValidationException("invalid review_status", {"review_status": str(review_status)})


class NovelRelationshipService:
    def __init__(self, session: AsyncSession = None):
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    async def _ensure_project_owner(self, project_id: str, user_id: str) -> None:
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

    async def _require_entity_in_project(self, project_id: str, entity_id: str) -> None:
        """Ensure the entity exists in ``project_id`` and is not soft-deleted."""
        entity = await self.db_ops.get_novel_entity(entity_id, project_id)
        if entity is None:
            raise NovelEntityNotFoundException(entity_id)

    async def _resolve_relationship(self, relationship_id: str, user_id: str) -> NovelRelationship:
        relationship = await self.db_ops.get_novel_relationship(relationship_id)
        if relationship is None:
            raise NovelRelationshipNotFoundException(relationship_id)
        await self._ensure_project_owner(relationship.project_id, user_id)
        return relationship

    # ------------------------------------------------------------------ #
    # Writes
    # ------------------------------------------------------------------ #
    async def create_relationship(
        self,
        project_id: str,
        user_id: str,
        *,
        relationship_type: str,
        source_entity_id: str,
        target_entity_id: str,
        is_directed: bool = True,
        description: Optional[str] = None,
        properties: Optional[dict] = None,
        assertion_kind: AssertionKind = AssertionKind.EXPLICIT,
        analysis_source: AnalysisSource = AnalysisSource.AI_EXTRACTED,
        confidence=None,
        review_status: KnowledgeReviewStatus = KnowledgeReviewStatus.CANDIDATE,
        narrative_from_chapter_id: Optional[str] = None,
        narrative_from_revision_id: Optional[str] = None,
        story_time_start: Optional[str] = None,
        story_time_end: Optional[str] = None,
        story_time_note: Optional[str] = None,
        superseded_relationship_id: Optional[str] = None,
    ) -> NovelRelationship:
        """Create a relationship assertion, optionally superseding a predecessor.

        The whole create+supersede runs in one repository transaction. When
        ``superseded_relationship_id`` is given the new assertion atomically
        replaces the old one (the old row stays, ``state = SUPERSEDED``). An
        identical existing assertion is reused instead of duplicated.
        """
        # 1. Validate input.
        await self._ensure_project_owner(project_id, user_id)
        if not relationship_type or not relationship_type.strip():
            raise ValidationException("relationship_type is required")
        if not isinstance(is_directed, bool):
            raise ValidationException("is_directed must be a boolean")
        if not source_entity_id or not target_entity_id:
            raise ValidationException("source_entity_id and target_entity_id are required")
        if source_entity_id == target_entity_id:
            raise ValidationException("a relationship cannot connect an entity to itself")
        _validate_review_status(review_status)

        # 2-3. Both endpoints must be live entities of the same project.
        await self._require_entity_in_project(project_id, source_entity_id)
        await self._require_entity_in_project(project_id, target_entity_id)

        if superseded_relationship_id is not None:
            predecessor = await self.db_ops.get_novel_relationship(superseded_relationship_id, project_id)
            if predecessor is None:
                raise NovelRelationshipNotFoundException(superseded_relationship_id)

        # 4-5. Normalise the fingerprint fields and compute the assertion key.
        assertion_key = build_relationship_assertion_key(
            project_id=project_id,
            source_entity_id=source_entity_id,
            target_entity_id=target_entity_id,
            relationship_type=relationship_type,
            is_directed=is_directed,
            narrative_from_chapter_id=narrative_from_chapter_id,
            story_time_start=story_time_start,
        )
        normalized_story_time = normalize_story_time(story_time_start)

        # 7. Reuse an existing ACTIVE assertion with the same key (idempotency).
        existing = await self.db_ops.get_active_relationship_by_assertion_key(project_id, assertion_key)
        if existing is not None:
            return existing

        # 6 + 9. Build and persist (atomically superseding any predecessor).
        relationship = NovelRelationship(
            project_id=project_id,
            relationship_type=relationship_type.strip(),
            source_entity_id=source_entity_id,
            target_entity_id=target_entity_id,
            is_directed=is_directed,
            description=description,
            properties=properties if properties is not None else {},
            assertion_kind=assertion_kind,
            analysis_source=analysis_source,
            confidence=confidence,
            review_status=review_status,
            state=AssertionState.ACTIVE,
            narrative_from_chapter_id=narrative_from_chapter_id,
            narrative_from_revision_id=narrative_from_revision_id,
            story_time_start=story_time_start,
            story_time_end=story_time_end,
            story_time_note=story_time_note,
            narrative_from_key=narrative_from_chapter_id if narrative_from_chapter_id is not None else "",
            story_time_key=normalized_story_time if normalized_story_time is not None else "",
            assertion_key=assertion_key,
        )
        result = await self.db_ops.create_relationship_superseding_atomic(relationship, superseded_relationship_id)
        if result is None:
            # A predecessor was requested but was no longer ACTIVE/owned.
            raise NovelRelationshipNotFoundException(superseded_relationship_id)
        return result

    async def update_relationship(
        self,
        relationship_id: str,
        user_id: str,
        *,
        description: Optional[str] = None,
        properties: Optional[dict] = None,
        confidence=None,
        review_status: Optional[KnowledgeReviewStatus] = None,
        story_time_end: Optional[str] = None,
        story_time_note: Optional[str] = None,
    ) -> NovelRelationship:
        """Update non-fingerprint fields. ``None`` means "no change"."""
        relationship = await self._resolve_relationship(relationship_id, user_id)

        values: Dict[str, object] = {}
        if review_status is not None:
            _validate_review_status(review_status)
            values["review_status"] = review_status
        if description is not None:
            values["description"] = description
        if properties is not None:
            values["properties"] = properties
        if confidence is not None:
            values["confidence"] = confidence
        if story_time_end is not None:
            values["story_time_end"] = story_time_end
        if story_time_note is not None:
            values["story_time_note"] = story_time_note

        if not values:
            return relationship

        updated = await self.db_ops.update_novel_relationship(relationship_id, relationship.project_id, values)
        if updated is None:
            raise NovelRelationshipNotFoundException(relationship_id)
        return updated

    async def supersede_relationship(
        self,
        relationship_id: str,
        user_id: str,
        superseded_by_relationship_id: str,
        *,
        narrative_to_chapter_id: Optional[str] = None,
        narrative_to_revision_id: Optional[str] = None,
    ) -> NovelRelationship:
        """Mark an ACTIVE relationship SUPERSEDED, pointing at an existing replacement.

        The replacement must be a live relationship of the same project and must
        itself still be ``ACTIVE``: an assertion can never be superseded by a
        historical row.
        """
        relationship = await self._resolve_relationship(relationship_id, user_id)
        replacement = await self.db_ops.get_novel_relationship(superseded_by_relationship_id, relationship.project_id)
        if replacement is None:
            raise NovelRelationshipNotFoundException(superseded_by_relationship_id)
        if replacement.id == relationship.id:
            raise NovelInvalidOperationException(
                "a relationship cannot supersede itself", {"relationship_id": relationship_id}
            )
        if replacement.state != AssertionState.ACTIVE:
            raise NovelInvalidOperationException(
                "replacement relationship is not in an active state",
                {"replacement_relationship_id": superseded_by_relationship_id, "state": replacement.state},
            )

        result = await self.db_ops.supersede_novel_relationship(
            relationship_id,
            relationship.project_id,
            superseded_by_relationship_id,
            narrative_to_chapter_id=narrative_to_chapter_id,
            narrative_to_revision_id=narrative_to_revision_id,
        )
        if result is None:
            raise NovelInvalidOperationException(
                "relationship is not in a supersedable state",
                {"relationship_id": relationship_id, "state": relationship.state},
            )
        return result

    async def delete_relationship(self, relationship_id: str, user_id: str) -> None:
        """Soft delete a relationship; the historical row is retained."""
        relationship = await self._resolve_relationship(relationship_id, user_id)
        deleted = await self.db_ops.soft_delete_novel_relationship(relationship_id, relationship.project_id)
        if not deleted:
            raise NovelRelationshipNotFoundException(relationship_id)

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #
    async def get_relationship(self, relationship_id: str, user_id: str) -> NovelRelationship:
        return await self._resolve_relationship(relationship_id, user_id)

    async def list_relationships(
        self,
        project_id: str,
        user_id: str,
        *,
        state: Optional[AssertionState] = None,
        include_deleted: bool = False,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[NovelRelationship]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_novel_relationships(
            project_id, state=state, include_deleted=include_deleted, limit=limit, offset=offset
        )

    async def list_relationships_by_entity(
        self,
        project_id: str,
        user_id: str,
        entity_id: str,
        *,
        active_only: bool = False,
        include_deleted: bool = False,
    ) -> List[NovelRelationship]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_relationships_by_entity(
            project_id, entity_id, active_only=active_only, include_deleted=include_deleted
        )

    async def get_active_relationship_by_assertion_key(
        self, project_id: str, user_id: str, assertion_key: str
    ) -> Optional[NovelRelationship]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.get_active_relationship_by_assertion_key(project_id, assertion_key)


novel_relationship_service = NovelRelationshipService()
