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

"""Candidate review service for novel knowledge (M2.4.2).

AI-extracted entities, aliases and relationships enter the knowledge layer as
``review_status = CANDIDATE`` (M2.4.1). This service is the only governed path
that turns a candidate into formal knowledge:

=====================  ================================  =========================
current status         CONFIRM                           REJECT
=====================  ================================  =========================
CANDIDATE              CANDIDATE -> CONFIRMED            CANDIDATE -> REJECTED
CONFIRMED              NovelReviewConflictException      NovelReviewConflictException
REJECTED               NovelReviewConflictException      NovelReviewConflictException
MERGED                 NovelReviewConflictException      NovelReviewConflictException
=====================  ================================  =========================

``MERGED`` is owned by :class:`NovelEntityMergeService` and is never produced
here. Every non-``CANDIDATE`` starting state is an explicit conflict: a repeated
or out-of-order review is rejected instead of silently succeeding.

Guarantees:

- **Project isolation** -- ownership is resolved through the owning project, so
  another user's candidate is indistinguishable from a missing one.
- **Atomic transition** -- field changes, the new status and the ``row_version``
  bump are applied by one conditional ``UPDATE`` in the repository (no
  read-modify-write window). A concurrent reviewer loses the compare-and-swap
  and receives :class:`NovelReviewConflictException`.
- **Evidence gating** -- a confirm requires at least one linked evidence row in
  ``VALID`` state. The check is repeated inside the same ``UPDATE`` statement,
  so a concurrent invalidation cannot race the transition. Evidence rows are
  only *read* here (through :class:`NovelEvidenceService`); the review never
  rewrites the chapter, revision, quote or span of an evidence row.
- **Formalisation order** -- an alias cannot be confirmed before its owning
  entity, and a relationship cannot be confirmed before both endpoints. The
  repository re-checks this inside the transition statement.
- **No destructive write** -- rejecting only changes ``review_status``; the row
  (and its evidence links) is retained.

Review-history note: every review also appends one immutable row to
``novel_knowledge_review_log`` (M2.7.2) — decision, full before/after
snapshots, both ``row_version`` values, reviewer, timestamp and note. The log
row is inserted inside the same transaction as the compare-and-swap, so a
review that loses the CAS (or fails validation) leaves no log behind, and the
log has no update/delete path.
"""

import logging
from enum import Enum
from typing import Any, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelEntityAliasConflictException,
    NovelEntityAliasNotFoundException,
    NovelEntityNotFoundException,
    NovelEvidenceNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelRelationshipNotFoundException,
    NovelReviewConflictException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    AssertionState,
    EntityAliasType,
    EvidenceValidityStatus,
    KnowledgeReviewStatus,
    NovelEntity,
    NovelEntityAlias,
    NovelEntityType,
    NovelRelationship,
)
from aperag.novel.knowledge_resolution import normalize_name
from aperag.novel.repositories import (
    REVIEW_WRITE_ENDPOINT_CONFLICT,
    REVIEW_WRITE_EVIDENCE_MISSING,
    REVIEW_WRITE_NOT_FOUND,
    REVIEW_WRITE_STATE_CONFLICT,
    REVIEW_WRITE_UNIQUE_CONFLICT,
    REVIEW_WRITE_UPDATED,
    REVIEW_WRITE_VERSION_CONFLICT,
    ReviewLogContext,
    ReviewWriteResult,
)
from aperag.service.novel_evidence_service import NovelEvidenceService
from aperag.utils.utils import utc_now

logger = logging.getLogger(__name__)


class ReviewDecision(str, Enum):
    """The two review decisions a candidate supports."""

    CONFIRM = "CONFIRM"
    REJECT = "REJECT"


#: Fields a reviewer may change before confirming an entity.
ENTITY_REVIEW_CHANGE_FIELDS = frozenset({"name", "entity_type", "description", "attributes", "confidence"})
#: Fields a reviewer may change before confirming an alias (never its entity).
ALIAS_REVIEW_CHANGE_FIELDS = frozenset({"alias_text", "alias_type", "description", "context_hint"})
#: Fields a reviewer may change before confirming a relationship (never its endpoints).
RELATIONSHIP_REVIEW_CHANGE_FIELDS = frozenset(
    {"description", "properties", "confidence", "story_time_end", "story_time_note"}
)


def _enum_value(value):
    return getattr(value, "value", value)


def _validate_confidence(value) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (0 <= value <= 1):
        raise ValidationException("confidence must be within [0, 1]", {"confidence": value})


class NovelKnowledgeReviewService:
    """Confirm / reject / modify-then-confirm novel knowledge candidates."""

    def __init__(self, session: AsyncSession = None):
        self._session = session
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _evidence_service(self) -> NovelEvidenceService:
        return NovelEvidenceService(session=self._session)

    async def _ensure_project_owner(self, project_id: str, user_id: str) -> None:
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

    async def _resolve_entity(self, entity_id: str, user_id: str) -> NovelEntity:
        entity = await self.db_ops.get_novel_entity(entity_id)
        if entity is None:
            raise NovelEntityNotFoundException(entity_id)
        # A non-owner must not learn that the entity exists.
        project = await self.db_ops.get_novel_project_by_id(entity.project_id, user_id)
        if project is None:
            raise NovelEntityNotFoundException(entity_id)
        return entity

    async def _resolve_alias(self, alias_id: str, user_id: str) -> NovelEntityAlias:
        alias = await self.db_ops.get_novel_entity_alias(alias_id)
        if alias is None:
            raise NovelEntityAliasNotFoundException(alias_id)
        project = await self.db_ops.get_novel_project_by_id(alias.project_id, user_id)
        if project is None:
            raise NovelEntityAliasNotFoundException(alias_id)
        return alias

    async def _resolve_relationship(self, relationship_id: str, user_id: str) -> NovelRelationship:
        relationship = await self.db_ops.get_novel_relationship(relationship_id)
        if relationship is None:
            raise NovelRelationshipNotFoundException(relationship_id)
        project = await self.db_ops.get_novel_project_by_id(relationship.project_id, user_id)
        if project is None:
            raise NovelRelationshipNotFoundException(relationship_id)
        return relationship

    @staticmethod
    def _target_status(decision) -> KnowledgeReviewStatus:
        if isinstance(decision, ReviewDecision):
            normalized = decision
        elif isinstance(decision, str):
            try:
                normalized = ReviewDecision(decision.strip().upper())
            except ValueError as exc:
                raise ValidationException("invalid review decision", {"decision": decision}) from exc
        else:
            raise ValidationException("invalid review decision", {"decision": str(decision)})
        if normalized == ReviewDecision.CONFIRM:
            return KnowledgeReviewStatus.CONFIRMED
        return KnowledgeReviewStatus.REJECTED

    @staticmethod
    def _expected_version(expected_row_version: Optional[int], current_row_version: int) -> int:
        if expected_row_version is None:
            return current_row_version
        if isinstance(expected_row_version, bool) or not isinstance(expected_row_version, int):
            raise ValidationException(
                "expected_row_version must be an integer", {"expected_row_version": expected_row_version}
            )
        return expected_row_version

    def _require_fresh_version(self, row, expected_row_version: Optional[int], resource: str, row_id: str) -> int:
        """Reject a stale reviewer snapshot before any other state check.

        A mismatch means another review committed since the caller read the
        row; reporting it as a version conflict is more precise than reporting
        the resulting status change. The repository repeats the compare-and-swap
        atomically, which also covers a race after this read.
        """
        expected = self._expected_version(expected_row_version, row.row_version)
        if expected != row.row_version:
            raise NovelReviewConflictException(
                "concurrent review detected; reload and retry",
                {
                    "resource": resource,
                    "resource_id": row_id,
                    "reason": "row_version_mismatch",
                    "current_row_version": row.row_version,
                    "expected_row_version": expected,
                },
            )
        return expected

    @staticmethod
    def _coerce_enum(enum_cls, value, field_name: str):
        if isinstance(value, enum_cls):
            return value
        if isinstance(value, str):
            try:
                return enum_cls(value.strip().upper())
            except ValueError as exc:
                raise ValidationException(f"invalid {field_name}", {field_name: value}) from exc
        raise ValidationException(f"invalid {field_name}", {field_name: str(value)})

    @staticmethod
    def _require_project_scope(row, project_id: Optional[str], not_found) -> None:
        """Reject a candidate that belongs to a different NovelProject.

        Used by the API layer, where ``project_id`` is part of the path and must
        be validated against the candidate; ``project_id`` is immutable, so this
        read-only guard cannot race with a later transition.
        """
        if project_id is not None and row.project_id != project_id:
            raise not_found

    @staticmethod
    def _require_candidate(row, resource: str, row_id: str) -> None:
        if row.review_status != KnowledgeReviewStatus.CANDIDATE:
            raise NovelReviewConflictException(
                f"only a CANDIDATE {resource} can be reviewed",
                {
                    "resource": resource,
                    "resource_id": row_id,
                    "reason": "invalid_state",
                    "current_status": _enum_value(row.review_status),
                },
            )

    def _require_active_assertion(self, row, resource: str) -> None:
        if row.state != AssertionState.ACTIVE:
            raise NovelInvalidOperationException(
                f"only an ACTIVE {resource} can be reviewed",
                {"resource": resource, "resource_id": row.id, "state": _enum_value(row.state)},
            )

    async def _require_valid_evidence(self, project_id: str, user_id: str, target_id: str, resource: str) -> None:
        """Raise unless ``target_id`` is linked to at least one VALID evidence row.

        Read-only: evidence content (chapter, revision, quote, span) is never
        modified by a review. The authoritative check is repeated atomically
        inside the repository transition statement.
        """
        evidence_service = self._evidence_service()
        links = await evidence_service.list_links_by_target(project_id, user_id, target_id)
        for link in links:
            try:
                evidence = await evidence_service.get_evidence(link.evidence_id, user_id)
            except NovelEvidenceNotFoundException:
                # The evidence was soft-deleted: its link stays, but it can no
                # longer validate a confirmation.
                continue
            if evidence is not None and evidence.validity_status == EvidenceValidityStatus.VALID:
                return
        raise NovelInvalidOperationException(
            f"{resource} cannot be confirmed without valid evidence",
            {"resource": resource, "resource_id": target_id, "reason": "no_valid_evidence"},
        )

    def _settle(
        self,
        result: ReviewWriteResult,
        *,
        resource: str,
        resource_id: str,
        not_found,
    ):
        """Translate a repository review outcome into the reviewed row or an exception."""
        if result.status == REVIEW_WRITE_UPDATED:
            return result.row
        if result.status == REVIEW_WRITE_NOT_FOUND:
            raise not_found

        row = result.row
        current_status = _enum_value(getattr(row, "review_status", None)) if row is not None else None
        if result.status == REVIEW_WRITE_VERSION_CONFLICT:
            raise NovelReviewConflictException(
                "concurrent review detected; reload and retry",
                {
                    "resource": resource,
                    "resource_id": resource_id,
                    "reason": "row_version_mismatch",
                    "current_row_version": getattr(row, "row_version", None),
                },
            )
        if result.status == REVIEW_WRITE_STATE_CONFLICT:
            raise NovelReviewConflictException(
                f"only a CANDIDATE {resource} can be reviewed",
                {
                    "resource": resource,
                    "resource_id": resource_id,
                    "reason": "invalid_state",
                    "current_status": current_status,
                },
            )
        if result.status == REVIEW_WRITE_EVIDENCE_MISSING:
            raise NovelInvalidOperationException(
                f"{resource} cannot be confirmed without valid evidence",
                {"resource": resource, "resource_id": resource_id, "reason": "no_valid_evidence"},
            )
        if result.status == REVIEW_WRITE_ENDPOINT_CONFLICT:
            raise NovelInvalidOperationException(
                f"{resource} cannot be confirmed before its endpoints are confirmed",
                {"resource": resource, "resource_id": resource_id, "reason": "endpoint_not_confirmed"},
            )
        raise NovelInvalidOperationException(
            "unexpected review outcome",
            {"resource": resource, "resource_id": resource_id, "status": result.status},
        )

    def _review_log(self, target_status, user_id: str, reviewed_at, note: Optional[str] = None) -> ReviewLogContext:
        """Audit context for the append-only review log of this transition."""
        decision = (
            ReviewDecision.CONFIRM.value
            if target_status == KnowledgeReviewStatus.CONFIRMED
            else ReviewDecision.REJECT.value
        )
        return ReviewLogContext(
            decision=decision,
            reviewed_by=user_id,
            reviewed_at=reviewed_at,
            note=note,
        )

    # ------------------------------------------------------------------ #
    # Change validation
    # ------------------------------------------------------------------ #
    def _entity_changes(self, changes: Optional[Dict[str, Any]]) -> Dict[str, object]:
        values: Dict[str, object] = dict(changes or {})
        unknown = set(values) - ENTITY_REVIEW_CHANGE_FIELDS
        if unknown:
            raise ValidationException("unsupported entity review changes", {"fields": sorted(unknown)})
        if "name" in values:
            name = values["name"]
            if not isinstance(name, str) or not name.strip():
                raise ValidationException("name must not be empty")
            if len(name.strip()) > 512:
                raise ValidationException("name is too long", {"max_length": 512})
            values["name"] = name.strip()
            values["normalized_name"] = normalize_name(name)
        if "entity_type" in values:
            values["entity_type"] = self._coerce_enum(NovelEntityType, values["entity_type"], "entity_type")
        if "attributes" in values and not isinstance(values["attributes"], dict):
            raise ValidationException("attributes must be an object")
        if "description" in values and values["description"] is not None:
            if not isinstance(values["description"], str):
                raise ValidationException("description must be a string or null")
        if "confidence" in values:
            _validate_confidence(values["confidence"])
        return values

    def _alias_changes(self, changes: Optional[Dict[str, Any]]) -> Dict[str, object]:
        values: Dict[str, object] = dict(changes or {})
        unknown = set(values) - ALIAS_REVIEW_CHANGE_FIELDS
        if unknown:
            raise ValidationException("unsupported alias review changes", {"fields": sorted(unknown)})
        if "alias_text" in values:
            alias_text = values["alias_text"]
            if not isinstance(alias_text, str) or not alias_text.strip():
                raise ValidationException("alias_text must not be empty")
            if len(alias_text.strip()) > 512:
                raise ValidationException("alias_text is too long", {"max_length": 512})
            values["alias_text"] = alias_text.strip()
            values["normalized_alias"] = normalize_name(alias_text)
        if "alias_type" in values:
            values["alias_type"] = self._coerce_enum(EntityAliasType, values["alias_type"], "alias_type")
        if "description" in values and values["description"] is not None:
            if not isinstance(values["description"], str):
                raise ValidationException("description must be a string or null")
        if "context_hint" in values and values["context_hint"] is not None:
            if not isinstance(values["context_hint"], str):
                raise ValidationException("context_hint must be a string or null")
        return values

    def _relationship_changes(self, changes: Optional[Dict[str, Any]]) -> Dict[str, object]:
        values: Dict[str, object] = dict(changes or {})
        unknown = set(values) - RELATIONSHIP_REVIEW_CHANGE_FIELDS
        if unknown:
            raise ValidationException("unsupported relationship review changes", {"fields": sorted(unknown)})
        if "description" in values and values["description"] is not None:
            if not isinstance(values["description"], str):
                raise ValidationException("description must be a string or null")
        if "properties" in values and not isinstance(values["properties"], dict):
            raise ValidationException("properties must be an object")
        if "confidence" in values:
            _validate_confidence(values["confidence"])
        for key in ("story_time_end", "story_time_note"):
            if key in values and values[key] is not None and not isinstance(values[key], str):
                raise ValidationException(f"{key} must be a string or null")
        return values

    # ------------------------------------------------------------------ #
    # Entity review
    # ------------------------------------------------------------------ #
    async def review_entity(
        self,
        entity_id: str,
        user_id: str,
        *,
        decision,
        changes: Optional[Dict[str, Any]] = None,
        review_note: Optional[str] = None,
        expected_row_version: Optional[int] = None,
        project_id: Optional[str] = None,
    ) -> NovelEntity:
        """Confirm or reject an entity candidate, optionally applying changes first.

        ``changes`` (see ``ENTITY_REVIEW_CHANGE_FIELDS``) and the status change
        are applied atomically. ``review_note`` is recorded on the entity, which
        is the only knowledge table that carries reviewer metadata.
        ``project_id`` optionally scopes the candidate to the project named in
        the request path; a mismatch is reported as not found.
        """
        entity = await self._resolve_entity(entity_id, user_id)
        self._require_project_scope(entity, project_id, NovelEntityNotFoundException(entity_id))
        target_status = self._target_status(decision)
        expected = self._require_fresh_version(entity, expected_row_version, "entity", entity_id)
        self._require_candidate(entity, "entity", entity_id)
        if target_status == KnowledgeReviewStatus.CONFIRMED:
            await self._require_valid_evidence(entity.project_id, user_id, entity.id, "entity")

        values = self._entity_changes(changes)
        reviewed_at = utc_now()
        result = await self.db_ops.review_novel_entity_atomic(
            project_id=entity.project_id,
            entity_id=entity.id,
            review_status=target_status,
            expected_row_version=expected,
            reviewed_by=user_id,
            reviewed_at=reviewed_at,
            review_note=review_note,
            changes=values,
            review_log=self._review_log(target_status, user_id, reviewed_at, review_note),
        )
        logger.info("entity %s reviewed as %s by %s", entity_id, _enum_value(target_status), user_id)
        return self._settle(
            result,
            resource="entity",
            resource_id=entity_id,
            not_found=NovelEntityNotFoundException(entity_id),
        )

    # ------------------------------------------------------------------ #
    # Alias review
    # ------------------------------------------------------------------ #
    async def review_alias(
        self,
        alias_id: str,
        user_id: str,
        *,
        decision,
        changes: Optional[Dict[str, Any]] = None,
        expected_row_version: Optional[int] = None,
        project_id: Optional[str] = None,
    ) -> NovelEntityAlias:
        """Confirm or reject an alias candidate, optionally applying changes first.

        An alias may only be confirmed after its owning entity is confirmed; it
        is never formalised on its own. ``review_note`` is not accepted because
        the alias table has no reviewer columns (see the module docstring).
        """
        alias = await self._resolve_alias(alias_id, user_id)
        self._require_project_scope(alias, project_id, NovelEntityAliasNotFoundException(alias_id))
        target_status = self._target_status(decision)
        expected = self._require_fresh_version(alias, expected_row_version, "alias", alias_id)
        self._require_candidate(alias, "alias", alias_id)
        self._require_active_assertion(alias, "alias")

        if target_status == KnowledgeReviewStatus.CONFIRMED:
            owning_entity = await self.db_ops.get_novel_entity(alias.entity_id, alias.project_id)
            if owning_entity is None:
                raise NovelEntityNotFoundException(alias.entity_id)
            if owning_entity.review_status != KnowledgeReviewStatus.CONFIRMED:
                raise NovelInvalidOperationException(
                    "an alias cannot be confirmed before its entity is confirmed",
                    {
                        "alias_id": alias_id,
                        "entity_id": alias.entity_id,
                        "entity_status": _enum_value(owning_entity.review_status),
                        "reason": "entity_not_confirmed",
                    },
                )
            await self._require_valid_evidence(alias.project_id, user_id, alias.id, "alias")

        values = self._alias_changes(changes)
        result = await self.db_ops.review_novel_entity_alias_atomic(
            project_id=alias.project_id,
            alias_id=alias.id,
            review_status=target_status,
            expected_row_version=expected,
            changes=values,
            review_log=self._review_log(target_status, user_id, utc_now()),
        )
        if result.status == REVIEW_WRITE_UNIQUE_CONFLICT:
            raise NovelEntityAliasConflictException(
                alias.entity_id, values.get("normalized_alias", alias.normalized_alias)
            )
        logger.info("alias %s reviewed as %s by %s", alias_id, _enum_value(target_status), user_id)
        return self._settle(
            result,
            resource="alias",
            resource_id=alias_id,
            not_found=NovelEntityAliasNotFoundException(alias_id),
        )

    # ------------------------------------------------------------------ #
    # Relationship review
    # ------------------------------------------------------------------ #
    async def review_relationship(
        self,
        relationship_id: str,
        user_id: str,
        *,
        decision,
        changes: Optional[Dict[str, Any]] = None,
        expected_row_version: Optional[int] = None,
        project_id: Optional[str] = None,
    ) -> NovelRelationship:
        """Confirm or reject a relationship candidate, optionally applying changes first.

        Both endpoints must be confirmed (and live) before the relationship can
        be confirmed; the check is enforced again inside the transition
        statement. ``review_note`` is not accepted (no reviewer columns).
        """
        relationship = await self._resolve_relationship(relationship_id, user_id)
        self._require_project_scope(relationship, project_id, NovelRelationshipNotFoundException(relationship_id))
        target_status = self._target_status(decision)
        expected = self._require_fresh_version(relationship, expected_row_version, "relationship", relationship_id)
        self._require_candidate(relationship, "relationship", relationship_id)
        self._require_active_assertion(relationship, "relationship")

        if target_status == KnowledgeReviewStatus.CONFIRMED:
            for endpoint_id in (relationship.source_entity_id, relationship.target_entity_id):
                endpoint = await self.db_ops.get_novel_entity(endpoint_id, relationship.project_id)
                if endpoint is None:
                    raise NovelEntityNotFoundException(endpoint_id)
                if endpoint.review_status != KnowledgeReviewStatus.CONFIRMED:
                    raise NovelInvalidOperationException(
                        "a relationship cannot be confirmed before both endpoints are confirmed",
                        {
                            "relationship_id": relationship_id,
                            "entity_id": endpoint_id,
                            "entity_status": _enum_value(endpoint.review_status),
                            "reason": "endpoint_not_confirmed",
                        },
                    )
            await self._require_valid_evidence(relationship.project_id, user_id, relationship.id, "relationship")

        values = self._relationship_changes(changes)
        result = await self.db_ops.review_novel_relationship_atomic(
            project_id=relationship.project_id,
            relationship_id=relationship.id,
            review_status=target_status,
            expected_row_version=expected,
            changes=values,
            review_log=self._review_log(target_status, user_id, utc_now()),
        )
        logger.info(
            "relationship %s reviewed as %s by %s",
            relationship_id,
            _enum_value(target_status),
            user_id,
        )
        return self._settle(
            result,
            resource="relationship",
            resource_id=relationship_id,
            not_found=NovelRelationshipNotFoundException(relationship_id),
        )


novel_knowledge_review_service = NovelKnowledgeReviewService()
