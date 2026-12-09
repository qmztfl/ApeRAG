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

"""Business service for novel knowledge entities (M2.3.2).

Reuses the M2.3.1 repository layer through :class:`AsyncDatabaseOps`; it does not
open its own sessions or run ad-hoc SQL. Ownership is always derived from the
owning project, so a cross-project / cross-user read is indistinguishable from a
missing row.

Business invariants enforced here:

- several same-name entities may coexist in one project; a name match only
  produces *candidates*, never an identity decision (§6.5);
- entities are never physically deleted (soft delete only);
- the caller never reaches another project's entities.
"""

import logging
from typing import Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelEntityNotFoundException,
    NovelProjectNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    AnalysisSource,
    AssertionKind,
    KnowledgeReviewStatus,
    NovelEntity,
    NovelEntityType,
)
from aperag.novel.knowledge_resolution import normalize_name

logger = logging.getLogger(__name__)


def _validate_review_status(review_status) -> None:
    if not isinstance(review_status, KnowledgeReviewStatus):
        raise ValidationException("invalid review_status", {"review_status": str(review_status)})


class NovelEntityService:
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

    async def _resolve_entity(self, entity_id: str, user_id: str) -> NovelEntity:
        entity = await self.db_ops.get_novel_entity(entity_id)
        if entity is None:
            raise NovelEntityNotFoundException(entity_id)
        # Ownership is derived from the owning project.
        await self._ensure_project_owner(entity.project_id, user_id)
        return entity

    # ------------------------------------------------------------------ #
    # Writes
    # ------------------------------------------------------------------ #
    async def create_entity(
        self,
        project_id: str,
        user_id: str,
        *,
        entity_type: NovelEntityType,
        name: str,
        description: Optional[str] = None,
        attributes: Optional[dict] = None,
        assertion_kind: AssertionKind = AssertionKind.EXPLICIT,
        analysis_source: AnalysisSource = AnalysisSource.AI_EXTRACTED,
        confidence=None,
        review_status: KnowledgeReviewStatus = KnowledgeReviewStatus.CANDIDATE,
    ) -> NovelEntity:
        """Create an entity in ``project_id``. Same-name entities may coexist."""
        await self._ensure_project_owner(project_id, user_id)
        if not isinstance(entity_type, NovelEntityType):
            raise ValidationException("invalid entity_type", {"entity_type": str(entity_type)})
        if not name or not name.strip():
            raise ValidationException("name is required")
        _validate_review_status(review_status)

        entity = NovelEntity(
            project_id=project_id,
            entity_type=entity_type,
            name=name.strip(),
            normalized_name=normalize_name(name),
            description=description,
            attributes=attributes if attributes is not None else {},
            assertion_kind=assertion_kind,
            analysis_source=analysis_source,
            confidence=confidence,
            review_status=review_status,
        )
        return await self.db_ops.create_novel_entity(entity)

    async def update_entity(
        self,
        entity_id: str,
        user_id: str,
        *,
        name: Optional[str] = None,
        entity_type: Optional[NovelEntityType] = None,
        description: Optional[str] = None,
        attributes: Optional[dict] = None,
        confidence=None,
        review_status: Optional[KnowledgeReviewStatus] = None,
        review_note: Optional[str] = None,
    ) -> NovelEntity:
        """Update mutable entity fields. ``None`` means "no change"."""
        entity = await self._resolve_entity(entity_id, user_id)

        values: Dict[str, object] = {}
        if name is not None:
            if not name.strip():
                raise ValidationException("name must not be empty")
            values["name"] = name.strip()
            values["normalized_name"] = normalize_name(name)
        if entity_type is not None:
            if not isinstance(entity_type, NovelEntityType):
                raise ValidationException("invalid entity_type", {"entity_type": str(entity_type)})
            values["entity_type"] = entity_type
        if review_status is not None:
            _validate_review_status(review_status)
            values["review_status"] = review_status
        if description is not None:
            values["description"] = description
        if attributes is not None:
            values["attributes"] = attributes
        if confidence is not None:
            values["confidence"] = confidence
        if review_note is not None:
            values["review_note"] = review_note

        if not values:
            return entity

        updated = await self.db_ops.update_novel_entity(entity_id, entity.project_id, values)
        if updated is None:
            raise NovelEntityNotFoundException(entity_id)
        return updated

    async def delete_entity(self, entity_id: str, user_id: str) -> None:
        """Soft delete an entity; the historical row is retained."""
        entity = await self._resolve_entity(entity_id, user_id)
        deleted = await self.db_ops.soft_delete_novel_entity(entity_id, entity.project_id)
        if not deleted:
            raise NovelEntityNotFoundException(entity_id)

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #
    async def get_entity(self, entity_id: str, user_id: str) -> NovelEntity:
        return await self._resolve_entity(entity_id, user_id)

    async def list_entities(
        self, project_id: str, user_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> List[NovelEntity]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_novel_entities(project_id, limit=limit, offset=offset)

    async def list_entities_by_type(
        self, project_id: str, user_id: str, entity_type: NovelEntityType
    ) -> List[NovelEntity]:
        await self._ensure_project_owner(project_id, user_id)
        if not isinstance(entity_type, NovelEntityType):
            raise ValidationException("invalid entity_type", {"entity_type": str(entity_type)})
        return await self.db_ops.list_novel_entities_by_type(project_id, entity_type)

    async def list_entities_by_review_status(
        self, project_id: str, user_id: str, review_status: KnowledgeReviewStatus
    ) -> List[NovelEntity]:
        await self._ensure_project_owner(project_id, user_id)
        _validate_review_status(review_status)
        return await self.db_ops.list_novel_entities_by_review_status(project_id, review_status)

    async def find_entity_candidates_by_name(self, project_id: str, user_id: str, name: str) -> List[NovelEntity]:
        """Return entities sharing ``name`` as *candidates*; never implies identity."""
        await self._ensure_project_owner(project_id, user_id)
        if not name or not name.strip():
            raise ValidationException("name is required")
        return await self.db_ops.list_novel_entities_by_normalized_name(project_id, normalize_name(name))


novel_entity_service = NovelEntityService()
