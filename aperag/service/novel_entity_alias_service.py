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

"""Business service for novel entity aliases (M2.3.2).

Reuses the M2.3.1 repository layer. Key rules:

- an alias always belongs to an existing, non-deleted entity of the *same*
  project;
- ACTIVE uniqueness is enforced by the DB partial unique index; a violation is
  surfaced as :class:`NovelEntityAliasConflictException` (never swallowed);
- superseding keeps history (``state = SUPERSEDED``) and is idempotent;
- aliases are never moved to another entity and never physically deleted.
"""

import logging
from typing import Dict, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelEntityAliasConflictException,
    NovelEntityAliasNotFoundException,
    NovelEntityNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    AssertionState,
    EntityAliasType,
    KnowledgeReviewStatus,
    NovelEntityAlias,
)
from aperag.novel.knowledge_resolution import normalize_name

logger = logging.getLogger(__name__)


def _validate_review_status(review_status) -> None:
    if not isinstance(review_status, KnowledgeReviewStatus):
        raise ValidationException("invalid review_status", {"review_status": str(review_status)})


class NovelEntityAliasService:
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

    async def _resolve_alias(self, alias_id: str, user_id: str) -> NovelEntityAlias:
        alias = await self.db_ops.get_novel_entity_alias(alias_id)
        if alias is None:
            raise NovelEntityAliasNotFoundException(alias_id)
        await self._ensure_project_owner(alias.project_id, user_id)
        return alias

    async def _require_entity_in_project(self, project_id: str, entity_id: str) -> None:
        """Ensure the entity exists in ``project_id`` and is not soft-deleted."""
        entity = await self.db_ops.get_novel_entity(entity_id, project_id)
        if entity is None:
            raise NovelEntityNotFoundException(entity_id)

    # ------------------------------------------------------------------ #
    # Writes
    # ------------------------------------------------------------------ #
    async def create_alias(
        self,
        project_id: str,
        user_id: str,
        *,
        entity_id: str,
        alias_type: EntityAliasType,
        alias_text: str,
        description: Optional[str] = None,
        context_hint: Optional[str] = None,
    ) -> NovelEntityAlias:
        """Create an ACTIVE alias for ``entity_id`` (same project)."""
        await self._ensure_project_owner(project_id, user_id)
        if not isinstance(alias_type, EntityAliasType):
            raise ValidationException("invalid alias_type", {"alias_type": str(alias_type)})
        if not alias_text or not alias_text.strip():
            raise ValidationException("alias_text is required")
        await self._require_entity_in_project(project_id, entity_id)

        normalized_alias = normalize_name(alias_text)
        alias = NovelEntityAlias(
            project_id=project_id,
            entity_id=entity_id,
            alias_type=alias_type,
            alias_text=alias_text.strip(),
            normalized_alias=normalized_alias,
            description=description,
            context_hint=context_hint,
        )
        try:
            return await self.db_ops.create_novel_entity_alias(alias)
        except IntegrityError as exc:
            # The ACTIVE (entity, normalized_alias, alias_type) unique index fired.
            # ``normalized_alias`` is a local (never read back from the rolled-back
            # instance), so building the error cannot trigger lazy IO.
            raise NovelEntityAliasConflictException(entity_id, normalized_alias) from exc

    async def update_alias(
        self,
        alias_id: str,
        user_id: str,
        *,
        alias_text: Optional[str] = None,
        alias_type: Optional[EntityAliasType] = None,
        description: Optional[str] = None,
        context_hint: Optional[str] = None,
        review_status: Optional[KnowledgeReviewStatus] = None,
    ) -> NovelEntityAlias:
        """Update mutable alias fields. The owning entity never changes."""
        alias = await self._resolve_alias(alias_id, user_id)

        values: Dict[str, object] = {}
        if alias_text is not None:
            if not alias_text.strip():
                raise ValidationException("alias_text must not be empty")
            values["alias_text"] = alias_text.strip()
            values["normalized_alias"] = normalize_name(alias_text)
        if alias_type is not None:
            if not isinstance(alias_type, EntityAliasType):
                raise ValidationException("invalid alias_type", {"alias_type": str(alias_type)})
            values["alias_type"] = alias_type
        if review_status is not None:
            _validate_review_status(review_status)
            values["review_status"] = review_status
        if description is not None:
            values["description"] = description
        if context_hint is not None:
            values["context_hint"] = context_hint

        if not values:
            return alias

        # Captured before the write: a failed flush expires the row, so the error
        # path must not read attributes back from it (that would be lazy IO on a
        # rolled-back instance).
        entity_id = alias.entity_id
        existing_normalized = alias.normalized_alias
        try:
            updated = await self.db_ops.update_novel_entity_alias(alias_id, alias.project_id, values)
        except IntegrityError as exc:
            raise NovelEntityAliasConflictException(
                entity_id, values.get("normalized_alias", existing_normalized)
            ) from exc
        if updated is None:
            raise NovelEntityAliasNotFoundException(alias_id)
        return updated

    async def supersede_alias(
        self,
        alias_id: str,
        user_id: str,
        superseded_by_alias_id: str,
        *,
        narrative_to_chapter_id: Optional[str] = None,
        narrative_to_revision_id: Optional[str] = None,
    ) -> NovelEntityAlias:
        """Mark an ACTIVE alias SUPERSEDED, pointing at its replacement.

        The replacement must be a live alias of the *same* entity in the same
        project and must itself still be ``ACTIVE``: an alias can never be
        superseded by (or chain into) a historical row. Repeating the same
        request is idempotent; history is retained.
        """
        alias = await self._resolve_alias(alias_id, user_id)
        replacement = await self.db_ops.get_novel_entity_alias(superseded_by_alias_id, alias.project_id)
        if replacement is None:
            raise NovelEntityAliasNotFoundException(superseded_by_alias_id)
        if replacement.id == alias.id:
            raise NovelInvalidOperationException("an alias cannot supersede itself", {"alias_id": alias_id})
        if replacement.entity_id != alias.entity_id:
            raise NovelInvalidOperationException(
                "an alias can only be superseded by an alias of the same entity",
                {
                    "alias_id": alias_id,
                    "entity_id": alias.entity_id,
                    "replacement_alias_id": superseded_by_alias_id,
                    "replacement_entity_id": replacement.entity_id,
                },
            )
        if replacement.state != AssertionState.ACTIVE:
            raise NovelInvalidOperationException(
                "replacement alias is not in an active state",
                {"replacement_alias_id": superseded_by_alias_id, "state": replacement.state},
            )

        result = await self.db_ops.supersede_novel_entity_alias(
            alias_id,
            alias.project_id,
            superseded_by_alias_id,
            narrative_to_chapter_id=narrative_to_chapter_id,
            narrative_to_revision_id=narrative_to_revision_id,
        )
        if result is None:
            raise NovelInvalidOperationException(
                "alias is not in a supersedable state",
                {"alias_id": alias_id, "state": alias.state},
            )
        return result

    async def delete_alias(self, alias_id: str, user_id: str) -> None:
        """Soft delete an alias; the historical row is retained."""
        alias = await self._resolve_alias(alias_id, user_id)
        deleted = await self.db_ops.soft_delete_novel_entity_alias(alias_id, alias.project_id)
        if not deleted:
            raise NovelEntityAliasNotFoundException(alias_id)

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #
    async def get_alias(self, alias_id: str, user_id: str) -> NovelEntityAlias:
        return await self._resolve_alias(alias_id, user_id)

    async def list_aliases(
        self,
        project_id: str,
        user_id: str,
        *,
        entity_id: Optional[str] = None,
        state: Optional[AssertionState] = None,
        include_deleted: bool = False,
    ) -> List[NovelEntityAlias]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_novel_entity_aliases(
            project_id, entity_id=entity_id, state=state, include_deleted=include_deleted
        )

    async def find_active_alias_candidates(
        self, project_id: str, user_id: str, alias_text: str
    ) -> List[NovelEntityAlias]:
        """Return ACTIVE aliases matching ``alias_text`` as candidates (§6.3)."""
        await self._ensure_project_owner(project_id, user_id)
        if not alias_text or not alias_text.strip():
            raise ValidationException("alias_text is required")
        return await self.db_ops.find_active_aliases_by_normalized_name(project_id, normalize_name(alias_text))


novel_entity_alias_service = NovelEntityAliasService()
