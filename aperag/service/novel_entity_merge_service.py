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

"""Business service for novel entity merge (M2.3.4).

Reuses the M2.3.1 repository layer through :class:`AsyncDatabaseOps`; it never
opens its own session, never runs ad-hoc SQL and never mutates ORM rows directly
(the whole write happens inside
:meth:`AsyncNovelEntityRepositoryMixin.merge_novel_entities_atomic`).

Responsibilities of this layer:

- ownership / existence / type / state validation (never trusting the caller);
- keeping the merge graph flat: a merged entity is rejected as a target and an
  entity that already absorbed others is rejected as a source, so neither
  ``a -> b -> c`` chains nor cycles can be created (many-into-one stays legal);
- translating the repository status constants into the project exception style;
- exposing the merge-log read side (by project / source / target).

Merge semantics implemented here are the **migration** semantics required by
M2.3.4: ACTIVE aliases, ACTIVE relationships and entity-evidence links are moved
onto the target, while historical (``SUPERSEDED`` / ``RETRACTED`` / soft-deleted)
rows keep their original ownership and pointers. That deliberately differs from
``docs/zh-CN/design/novel_knowledge_model_design.md`` §7.2, which describes
adding target-side assertions and leaving the source knowledge untouched; the
task specification for this milestone takes precedence (the design document is
intentionally left as-is).
"""

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelEntityMergeConflictException,
    NovelEntityNotFoundException,
    NovelEntityTypeMismatchException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    KnowledgeReviewStatus,
    MergeOperationType,
    NovelEntity,
    NovelEntityMergeLog,
)
from aperag.novel.repositories import (
    ENTITY_MERGE_ALREADY_MERGED,
    ENTITY_MERGE_INVALID_STATE,
    ENTITY_MERGE_MERGED,
    ENTITY_MERGE_NOT_FOUND,
    ENTITY_MERGE_SELF_MERGE,
)

logger = logging.getLogger(__name__)

#: Guard against an unbounded walk when following ``merged_into_entity_id``.
MAX_MERGE_CHAIN_DEPTH = 32


@dataclass
class EntityMergeOutcome:
    """Result of a successful (or idempotently replayed) entity merge.

    ``already_merged`` is ``True`` when the requested ``source -> target`` merge
    had already been performed: the existing merge log is returned, nothing was
    written and every counter stays ``0``.
    """

    source_entity: NovelEntity
    target_entity: NovelEntity
    merge_log: NovelEntityMergeLog
    already_merged: bool = False
    aliases_migrated: int = 0
    aliases_superseded: int = 0
    relationships_migrated: int = 0
    relationships_superseded: int = 0
    relationships_retracted: int = 0
    entity_evidence_migrated: int = 0
    entity_evidence_kept: int = 0

    @property
    def stats(self) -> Dict[str, int]:
        """Merge counters as a plain dict (handy for API responses / logging)."""
        return {
            "aliases_migrated": self.aliases_migrated,
            "aliases_superseded": self.aliases_superseded,
            "relationships_migrated": self.relationships_migrated,
            "relationships_superseded": self.relationships_superseded,
            "relationships_retracted": self.relationships_retracted,
            "entity_evidence_migrated": self.entity_evidence_migrated,
            "entity_evidence_kept": self.entity_evidence_kept,
        }


class NovelEntityMergeService:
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

    async def _require_entity(self, project_id: str, entity_id: str) -> NovelEntity:
        """Load a live entity of ``project_id`` (soft-deleted ⇒ not found)."""
        entity = await self.db_ops.get_novel_entity(entity_id, project_id)
        if entity is None:
            raise NovelEntityNotFoundException(entity_id)
        return entity

    async def _assert_no_merge_cycle(self, project_id: str, source: NovelEntity, target: NovelEntity) -> None:
        """Reject a merge whose target already leads back to the source.

        A merge chain cannot be created through the API (a ``MERGED`` target is
        rejected first); this walk is the defence-in-depth check for inconsistent
        legacy rows, and it stops on a repeated id so a data cycle cannot loop.
        """
        details = {"source_entity_id": source.id, "target_entity_id": target.id}
        seen = set()
        current_id = target.merged_into_entity_id
        depth = 0
        while current_id is not None:
            if current_id == source.id:
                raise NovelEntityMergeConflictException(
                    "the merge would create a cycle between the two entities", details
                )
            if current_id in seen or depth >= MAX_MERGE_CHAIN_DEPTH:
                raise NovelEntityMergeConflictException("the target entity is already part of a merge chain", details)
            seen.add(current_id)
            parent = await self.db_ops.get_novel_entity(current_id, project_id)
            current_id = parent.merged_into_entity_id if parent is not None else None
            depth += 1

    async def _validate_merge_pair(self, project_id: str, source: NovelEntity, target: NovelEntity) -> None:
        """Reject every state that must not reach the repository."""
        if source.entity_type != target.entity_type:
            raise NovelEntityTypeMismatchException(source.id, target.id, source.entity_type, target.entity_type)

        source_merged = source.review_status == KnowledgeReviewStatus.MERGED or source.merged_into_entity_id is not None
        if source_merged:
            if source.merged_into_entity_id == target.id:
                # Idempotent replay: the repository returns the existing log.
                return
            raise NovelEntityMergeConflictException(
                "source entity is already merged into another entity",
                {
                    "source_entity_id": source.id,
                    "target_entity_id": target.id,
                    "merged_into_entity_id": source.merged_into_entity_id,
                },
            )

        target_merged = target.review_status == KnowledgeReviewStatus.MERGED or target.merged_into_entity_id is not None
        if target_merged:
            # Merging into a merged entity would build a chain / cycle of merges.
            raise NovelEntityMergeConflictException(
                "target entity is already merged into another entity",
                {
                    "source_entity_id": source.id,
                    "target_entity_id": target.id,
                    "merged_into_entity_id": target.merged_into_entity_id,
                },
            )

        # A merge target that already absorbed other entities must stay the head
        # of its merge group: merging it again would create a chain such as
        # ``a -> b -> c`` (many-into-one stays allowed, one-into-another does not).
        absorbed = await self.db_ops.list_merge_logs_by_target(project_id, source.id)
        if absorbed:
            raise NovelEntityMergeConflictException(
                "the source entity has already absorbed merged entities; merging it would create a merge chain",
                {
                    "source_entity_id": source.id,
                    "target_entity_id": target.id,
                    "absorbed_entity_count": len(absorbed),
                },
            )

        await self._assert_no_merge_cycle(project_id, source, target)

    # ------------------------------------------------------------------ #
    # Writes
    # ------------------------------------------------------------------ #
    async def merge_entities(
        self,
        project_id: str,
        user_id: str,
        source_entity_id: str,
        target_entity_id: str,
        merge_type: MergeOperationType = MergeOperationType.MANUAL_MERGE,
        reason: Optional[str] = None,
    ) -> EntityMergeOutcome:
        """Merge ``source_entity_id`` into ``target_entity_id``.

        The source keeps existing as ``review_status=MERGED`` with
        ``merged_into_entity_id`` pointing at the target, while ACTIVE aliases,
        relationships and entity-evidence links are migrated onto the target (see
        the module docstring for the conflict rules). Repeating the same request
        returns the original merge log without writing anything.
        """
        if not isinstance(merge_type, MergeOperationType):
            raise ValidationException("invalid merge_type", {"merge_type": str(merge_type)})
        if not source_entity_id or not target_entity_id:
            raise ValidationException("source_entity_id and target_entity_id are required")
        if source_entity_id == target_entity_id:
            raise NovelInvalidOperationException(
                "an entity cannot be merged into itself", {"entity_id": source_entity_id}
            )

        await self._ensure_project_owner(project_id, user_id)
        source = await self._require_entity(project_id, source_entity_id)
        target = await self._require_entity(project_id, target_entity_id)
        await self._validate_merge_pair(project_id, source, target)

        result = await self.db_ops.merge_novel_entities_atomic(
            project_id,
            source.id,
            target.id,
            merge_type=merge_type,
            reason=reason,
            operated_by=user_id,
        )
        details = {"source_entity_id": source.id, "target_entity_id": target.id}

        if result.status == ENTITY_MERGE_MERGED:
            logger.info(
                "merged novel entity %s into %s (aliases=%s, relationships=%s, evidence=%s)",
                source.id,
                target.id,
                result.aliases_migrated,
                result.relationships_migrated,
                result.entity_evidence_migrated,
            )
            return EntityMergeOutcome(
                source_entity=result.source_entity,
                target_entity=result.target_entity,
                merge_log=result.merge_log,
                aliases_migrated=result.aliases_migrated,
                aliases_superseded=result.aliases_superseded,
                relationships_migrated=result.relationships_migrated,
                relationships_superseded=result.relationships_superseded,
                relationships_retracted=result.relationships_retracted,
                entity_evidence_migrated=result.entity_evidence_migrated,
                entity_evidence_kept=result.entity_evidence_kept,
            )
        if result.status == ENTITY_MERGE_ALREADY_MERGED:
            return EntityMergeOutcome(
                source_entity=result.source_entity,
                target_entity=result.target_entity,
                merge_log=result.merge_log,
                already_merged=True,
            )
        if result.status == ENTITY_MERGE_SELF_MERGE:  # pragma: no cover - pre-checked above
            raise NovelInvalidOperationException("an entity cannot be merged into itself", details)
        if result.status == ENTITY_MERGE_NOT_FOUND:  # pragma: no cover - pre-checked above
            raise NovelEntityMergeConflictException("the entities changed while merging; reload and retry", details)
        if result.status == ENTITY_MERGE_INVALID_STATE:
            raise NovelEntityMergeConflictException("the entities are no longer in a mergeable state", details)
        raise RuntimeError(f"unexpected entity merge status: {result.status}")

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #
    async def list_merge_logs(
        self, project_id: str, user_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> List[NovelEntityMergeLog]:
        """List the project's merge logs (append-only audit trail)."""
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_merge_logs_by_project(project_id, limit=limit, offset=offset)

    async def list_merge_logs_by_source(
        self, project_id: str, user_id: str, source_entity_id: str
    ) -> List[NovelEntityMergeLog]:
        """List the merge logs whose disappearing side is ``source_entity_id``."""
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_merge_logs_by_source(project_id, source_entity_id)

    async def list_merge_logs_by_target(
        self, project_id: str, user_id: str, target_entity_id: str
    ) -> List[NovelEntityMergeLog]:
        """List the merge logs whose surviving side is ``target_entity_id``."""
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_merge_logs_by_target(project_id, target_entity_id)


novel_entity_merge_service = NovelEntityMergeService()
