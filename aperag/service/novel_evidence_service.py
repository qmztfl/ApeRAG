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

"""Business service for novel evidence and its links (M2.3.3).

Reuses the M2.3.1 repository layer through :class:`AsyncDatabaseOps`; it never
opens its own sessions or runs ad-hoc SQL. Two responsibilities live here:

- **Evidence** -- a traceable span of a revision, a chapter-level anchor, or an
  independent Document quote. The DB CHECK/unique constraints are the final
  arbiter; this service owns source validation, the ``quote_hash`` computation
  and the natural-key idempotency (§3.4).
- **Evidence links** -- the three isomorphic associations
  (Entity/EntityAlias/Relationship ↔ Evidence). ``create_link`` already enforces
  project ownership and duplicate handling; the service adds the soft-delete
  checks and business validation on top (§5.1).
"""

import hashlib
import logging
import re
from typing import Dict, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelEntityAliasNotFoundException,
    NovelEntityNotFoundException,
    NovelEvidenceConflictException,
    NovelEvidenceLinkNotFoundException,
    NovelEvidenceNotFoundException,
    NovelProjectNotFoundException,
    NovelRelationshipNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    AnalysisSource,
    EvidenceLinkType,
    EvidenceType,
    EvidenceValidityStatus,
    NovelEntityAliasEvidence,
    NovelEntityEvidence,
    NovelEvidence,
    NovelRelationshipEvidence,
)

logger = logging.getLogger(__name__)

#: The only ``span_unit`` value M2.1 allows (offsets are Unicode code points).
SPAN_UNIT_CHAR = "char"

#: Update allow-list (identity fields and validity status are intentionally absent).
_ALLOWED_EVIDENCE_UPDATE_FIELDS = frozenset(
    {
        "quote",
        "quote_hash",
        "evidence_type",
        "span_start",
        "span_end",
        "span_unit",
        "confidence",
        "analysis_source",
        "analysis_run_id",
    }
)


def _quote_hash(value: str) -> str:
    """``sha256`` of ``value`` encoded as UTF-8 (the ``quote_hash`` contract)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


#: A SHA-256 hex digest: exactly 64 hexadecimal characters, no whitespace/affixes.
_QUOTE_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _validate_quote_hash(quote_hash: str) -> None:
    """Reject any ``quote_hash`` that is not a 64-char SHA-256 hex digest."""
    if not _QUOTE_HASH_RE.fullmatch(quote_hash):
        raise ValidationException(
            "quote_hash must be a 64-character SHA-256 hexadecimal digest", {"quote_hash": quote_hash}
        )


class NovelEvidenceService:
    def __init__(self, session: AsyncSession = None):
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    async def _ensure_project_owner(self, project_id: str, user_id: str):
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)
        return project

    async def _resolve_evidence(self, evidence_id: str, user_id: str) -> NovelEvidence:
        evidence = await self.db_ops.get_novel_evidence(evidence_id)
        if evidence is None:
            raise NovelEvidenceNotFoundException(evidence_id)
        await self._ensure_project_owner(evidence.project_id, user_id)
        return evidence

    async def _validate_source(
        self,
        project,
        user_id: str,
        *,
        chapter_id: Optional[str],
        revision_id: Optional[str],
        document_id: Optional[str],
    ) -> None:
        """Validate the chapter/revision/document provenance of an evidence row (§3.2)."""
        if revision_id is not None:
            # A revision is only meaningful inside its chapter (§3.2 rule 4).
            if chapter_id is None:
                raise ValidationException("revision_id requires chapter_id")
            revision = await self.db_ops.get_chapter_revision(revision_id)
            if revision is None:
                raise ValidationException("revision not found", {"revision_id": revision_id})
            if revision.chapter_id != chapter_id:
                raise ValidationException(
                    "revision does not belong to the chapter",
                    {"revision_id": revision_id, "chapter_id": chapter_id},
                )
            chapter = await self.db_ops.get_novel_chapter(chapter_id, project.id)
            if chapter is None:
                raise ValidationException("chapter does not belong to the project", {"chapter_id": chapter_id})
        elif chapter_id is not None:
            # Chapter-level evidence (e.g. a chapter mirror Document); no revision.
            chapter = await self.db_ops.get_novel_chapter(chapter_id, project.id)
            if chapter is None:
                raise ValidationException("chapter does not belong to the project", {"chapter_id": chapter_id})

        if chapter_id is None and document_id is None:
            raise ValidationException("evidence requires a chapter or a document source")

        if document_id is not None:
            # document_id is an app-layer relation: resolve it through the project's
            # dedicated collection so it can never reach another project's document.
            if not project.collection_id:
                raise ValidationException(
                    "project has no collection to resolve the document against",
                    {"project_id": project.id, "document_id": document_id},
                )
            document = await self.db_ops.query_document(user_id, project.collection_id, document_id)
            if document is None:
                raise ValidationException("document does not belong to the project", {"document_id": document_id})

    def _validate_span(
        self,
        *,
        revision_id: Optional[str],
        span_start: Optional[int],
        span_end: Optional[int],
        span_unit: str,
    ) -> None:
        """Validate the optional span: paired, non-negative, left-closed right-open (§3.3)."""
        if (span_start is None) != (span_end is None):
            raise ValidationException("span_start and span_end must be provided together")
        if span_start is None:
            return
        if span_unit != SPAN_UNIT_CHAR:
            raise ValidationException("unsupported span_unit", {"span_unit": span_unit})
        if span_start < 0:
            raise ValidationException("span_start must be >= 0", {"span_start": span_start})
        if span_end < span_start:
            raise ValidationException(
                "span_end must be >= span_start", {"span_start": span_start, "span_end": span_end}
            )
        if revision_id is None:
            raise ValidationException("a span requires a revision")

    def _resolve_quote(self, quote: Optional[str], quote_hash: Optional[str]):
        """Return ``(quote, quote_hash)``; an empty quote is not turned into evidence (§3.3).

        A supplied ``quote_hash`` is always shape-checked first; when a ``quote``
        is also supplied the digest must match the UTF-8 SHA-256 of that exact
        text (no normalisation, stripping or re-encoding is applied). Hex digests
        are case-insensitive, so the comparison ignores letter case and the
        canonical lower-case digest is what gets persisted.
        """
        if quote_hash is not None:
            _validate_quote_hash(quote_hash)
        if quote:
            computed = _quote_hash(quote)
            if quote_hash is not None and quote_hash.lower() != computed.lower():
                raise ValidationException("quote_hash does not match quote", {"quote_hash": quote_hash})
            return quote, computed
        return None, quote_hash

    @staticmethod
    def _natural_key(
        *,
        evidence_type,
        revision_id: Optional[str],
        document_id: Optional[str],
        span_start: Optional[int],
        span_end: Optional[int],
        quote_hash: Optional[str],
    ) -> Dict[str, object]:
        return {
            "evidence_type": evidence_type,
            "revision_id": revision_id,
            "document_id": document_id,
            "span_start": span_start,
            "span_end": span_end,
            "quote_hash": quote_hash,
        }

    # ------------------------------------------------------------------ #
    # Evidence writes
    # ------------------------------------------------------------------ #
    async def create_evidence(
        self,
        project_id: str,
        user_id: str,
        *,
        evidence_type: EvidenceType = EvidenceType.NARRATION,
        analysis_source: AnalysisSource = AnalysisSource.AI_EXTRACTED,
        chapter_id: Optional[str] = None,
        revision_id: Optional[str] = None,
        document_id: Optional[str] = None,
        quote: Optional[str] = None,
        quote_hash: Optional[str] = None,
        span_start: Optional[int] = None,
        span_end: Optional[int] = None,
        span_unit: str = SPAN_UNIT_CHAR,
        confidence=None,
        analysis_run_id: Optional[str] = None,
    ) -> NovelEvidence:
        """Create (or reuse) a traceable evidence item.

        Identical natural keys reuse the existing live row; different keys (other
        revision/document/span/quote) create independent rows.
        """
        project = await self._ensure_project_owner(project_id, user_id)
        if not isinstance(evidence_type, EvidenceType):
            raise ValidationException("invalid evidence_type", {"evidence_type": str(evidence_type)})
        if not isinstance(analysis_source, AnalysisSource):
            raise ValidationException("invalid analysis_source", {"analysis_source": str(analysis_source)})

        await self._validate_source(
            project, user_id, chapter_id=chapter_id, revision_id=revision_id, document_id=document_id
        )
        self._validate_span(revision_id=revision_id, span_start=span_start, span_end=span_end, span_unit=span_unit)
        resolved_quote, resolved_quote_hash = self._resolve_quote(quote, quote_hash)

        if span_start is None and resolved_quote_hash is None:
            raise ValidationException("evidence requires a span or a quote_hash anchor")

        natural_key = self._natural_key(
            evidence_type=evidence_type,
            revision_id=revision_id,
            document_id=document_id,
            span_start=span_start,
            span_end=span_end,
            quote_hash=resolved_quote_hash,
        )
        existing = await self.db_ops.find_novel_evidence_by_natural_key(project_id, **natural_key)
        if existing is not None:
            return existing

        evidence = NovelEvidence(
            project_id=project_id,
            chapter_id=chapter_id,
            revision_id=revision_id,
            document_id=document_id,
            quote=resolved_quote,
            quote_hash=resolved_quote_hash,
            span_start=span_start,
            span_end=span_end,
            span_unit=span_unit,
            evidence_type=evidence_type,
            confidence=confidence,
            analysis_source=analysis_source,
            analysis_run_id=analysis_run_id,
            validity_status=EvidenceValidityStatus.VALID,
        )
        return await self.db_ops.create_novel_evidence_idempotent(evidence, **natural_key)

    async def update_evidence(
        self,
        evidence_id: str,
        user_id: str,
        *,
        quote: Optional[str] = None,
        evidence_type: Optional[EvidenceType] = None,
        span_start: Optional[int] = None,
        span_end: Optional[int] = None,
        span_unit: Optional[str] = None,
        confidence=None,
        analysis_source: Optional[AnalysisSource] = None,
        analysis_run_id: Optional[str] = None,
    ) -> NovelEvidence:
        """Update mutable evidence fields. ``None`` means "no change".

        The source identity (``project_id``/``chapter_id``/``revision_id``/
        ``document_id``) and ``validity_status`` are not parameters, so they can
        never be changed here. Changing ``quote`` recomputes ``quote_hash`` and
        re-checks the natural key.
        """
        evidence = await self._resolve_evidence(evidence_id, user_id)

        values: Dict[str, object] = {}
        if evidence_type is not None:
            if not isinstance(evidence_type, EvidenceType):
                raise ValidationException("invalid evidence_type", {"evidence_type": str(evidence_type)})
            values["evidence_type"] = evidence_type
        if analysis_source is not None:
            if not isinstance(analysis_source, AnalysisSource):
                raise ValidationException("invalid analysis_source", {"analysis_source": str(analysis_source)})
            values["analysis_source"] = analysis_source
        if quote is not None:
            if not quote:
                raise ValidationException("quote must not be empty")
            values["quote"] = quote
            values["quote_hash"] = _quote_hash(quote)
        if span_start is not None or span_end is not None:
            if span_start is None or span_end is None:
                raise ValidationException("span_start and span_end must be provided together")
            self._validate_span(
                revision_id=evidence.revision_id,
                span_start=span_start,
                span_end=span_end,
                span_unit=span_unit or evidence.span_unit or SPAN_UNIT_CHAR,
            )
            values["span_start"] = span_start
            values["span_end"] = span_end
            if span_unit is not None:
                values["span_unit"] = span_unit
        if confidence is not None:
            values["confidence"] = confidence
        if analysis_run_id is not None:
            values["analysis_run_id"] = analysis_run_id

        if not values:
            return evidence

        unknown = set(values) - _ALLOWED_EVIDENCE_UPDATE_FIELDS
        if unknown:  # defensive: the signature already blocks identity fields
            raise ValidationException("unsupported evidence update fields", {"fields": sorted(unknown)})

        # Re-derive the prospective natural key and reject a collision before writing.
        prospective = self._natural_key(
            evidence_type=values.get("evidence_type", evidence.evidence_type),
            revision_id=evidence.revision_id,
            document_id=evidence.document_id,
            span_start=values.get("span_start", evidence.span_start),
            span_end=values.get("span_end", evidence.span_end),
            quote_hash=values.get("quote_hash", evidence.quote_hash),
        )
        conflict = await self.db_ops.find_novel_evidence_by_natural_key(evidence.project_id, **prospective)
        if conflict is not None and conflict.id != evidence.id:
            raise NovelEvidenceConflictException(evidence_id, detail="natural key already used")

        try:
            updated = await self.db_ops.update_novel_evidence(evidence_id, evidence.project_id, values)
        except IntegrityError as exc:
            raise NovelEvidenceConflictException(evidence_id, detail="natural key already used") from exc
        if updated is None:
            raise NovelEvidenceNotFoundException(evidence_id)
        return updated

    async def delete_evidence(self, evidence_id: str, user_id: str) -> None:
        """Soft delete an evidence item; links and knowledge rows are untouched."""
        evidence = await self._resolve_evidence(evidence_id, user_id)
        deleted = await self.db_ops.soft_delete_novel_evidence(evidence_id, evidence.project_id)
        if not deleted:
            raise NovelEvidenceNotFoundException(evidence_id)

    # ------------------------------------------------------------------ #
    # Evidence validity transitions
    # ------------------------------------------------------------------ #
    async def mark_stale(self, evidence_id: str, user_id: str, reason: str, *, at=None) -> NovelEvidence:
        """Mark a VALID evidence STALE (body advanced). Idempotent (§6)."""
        evidence = await self._resolve_evidence(evidence_id, user_id)
        if not reason or not reason.strip():
            raise ValidationException("reason is required")
        await self.db_ops.mark_evidence_stale(evidence.id, evidence.project_id, reason, at=at)
        return await self.db_ops.get_novel_evidence(evidence.id, evidence.project_id)

    async def invalidate(
        self, evidence_id: str, user_id: str, reason: str, *, invalidated_by: Optional[str] = None, at=None
    ) -> NovelEvidence:
        """Mark an evidence INVALIDATED with reason/time/operator. Idempotent (§6)."""
        evidence = await self._resolve_evidence(evidence_id, user_id)
        if not reason or not reason.strip():
            raise ValidationException("reason is required")
        await self.db_ops.invalidate_evidence(
            evidence.id, evidence.project_id, reason, invalidated_by=invalidated_by or user_id, at=at
        )
        return await self.db_ops.get_novel_evidence(evidence.id, evidence.project_id)

    async def restore_validity(self, evidence_id: str, user_id: str) -> NovelEvidence:
        """Restore an evidence to VALID, clearing stale/invalidated fields. Idempotent (§6)."""
        evidence = await self._resolve_evidence(evidence_id, user_id)
        await self.db_ops.restore_evidence_validity(evidence.id, evidence.project_id)
        return await self.db_ops.get_novel_evidence(evidence.id, evidence.project_id)

    # ------------------------------------------------------------------ #
    # Evidence reads
    # ------------------------------------------------------------------ #
    async def get_evidence(self, evidence_id: str, user_id: str) -> NovelEvidence:
        return await self._resolve_evidence(evidence_id, user_id)

    async def list_evidence(
        self,
        project_id: str,
        user_id: str,
        *,
        validity_status: Optional[EvidenceValidityStatus] = None,
        include_deleted: bool = False,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[NovelEvidence]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_novel_evidence(
            project_id,
            validity_status=validity_status,
            include_deleted=include_deleted,
            limit=limit,
            offset=offset,
        )

    async def list_evidence_by_revision(
        self, project_id: str, user_id: str, revision_id: str, *, include_deleted: bool = False
    ) -> List[NovelEvidence]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_evidence_by_revision(project_id, revision_id, include_deleted=include_deleted)

    async def list_evidence_by_chapter(
        self, project_id: str, user_id: str, chapter_id: str, *, include_deleted: bool = False
    ) -> List[NovelEvidence]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_evidence_by_chapter(project_id, chapter_id, include_deleted=include_deleted)

    async def list_evidence_by_document(
        self, project_id: str, user_id: str, document_id: str, *, include_deleted: bool = False
    ) -> List[NovelEvidence]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_evidence_by_document(project_id, document_id, include_deleted=include_deleted)

    # ------------------------------------------------------------------ #
    # Evidence links
    # ------------------------------------------------------------------ #
    def _validate_link(self, link_type, weight) -> None:
        if not isinstance(link_type, EvidenceLinkType):
            raise ValidationException("invalid link_type", {"link_type": str(link_type)})
        if weight is not None:
            if not isinstance(weight, (int, float)) or isinstance(weight, bool) or not (0 <= weight <= 1):
                raise ValidationException("weight must be within [0, 1]", {"weight": weight})

    async def _require_live_evidence(self, project_id: str, evidence_id: str) -> NovelEvidence:
        evidence = await self.db_ops.get_novel_evidence(evidence_id, project_id)
        if evidence is None:
            raise NovelEvidenceNotFoundException(evidence_id)
        return evidence

    async def _create_link(self, link, project_id: str, target_id: str):
        created = await self.db_ops.create_link(link)
        if created is None:
            # create_link could not confirm both sides belong to the project.
            raise ValidationException(
                "evidence link target does not belong to the project",
                {"project_id": project_id, "target_id": target_id},
            )
        return created

    async def link_entity_evidence(
        self,
        project_id: str,
        user_id: str,
        *,
        entity_id: str,
        evidence_id: str,
        link_type: EvidenceLinkType = EvidenceLinkType.SUPPORTS,
        weight=None,
    ) -> NovelEntityEvidence:
        """Associate an entity with an evidence item (idempotent)."""
        await self._ensure_project_owner(project_id, user_id)
        self._validate_link(link_type, weight)
        await self._require_live_evidence(project_id, evidence_id)
        entity = await self.db_ops.get_novel_entity(entity_id, project_id)
        if entity is None:
            raise NovelEntityNotFoundException(entity_id)
        link = NovelEntityEvidence(
            project_id=project_id,
            entity_id=entity_id,
            evidence_id=evidence_id,
            link_type=link_type,
            weight=weight,
        )
        return await self._create_link(link, project_id, entity_id)

    async def link_alias_evidence(
        self,
        project_id: str,
        user_id: str,
        *,
        alias_id: str,
        evidence_id: str,
        link_type: EvidenceLinkType = EvidenceLinkType.SUPPORTS,
        weight=None,
    ) -> NovelEntityAliasEvidence:
        """Associate an entity alias with an evidence item (idempotent)."""
        await self._ensure_project_owner(project_id, user_id)
        self._validate_link(link_type, weight)
        await self._require_live_evidence(project_id, evidence_id)
        alias = await self.db_ops.get_novel_entity_alias(alias_id, project_id)
        if alias is None:
            raise NovelEntityAliasNotFoundException(alias_id)
        link = NovelEntityAliasEvidence(
            project_id=project_id,
            alias_id=alias_id,
            evidence_id=evidence_id,
            link_type=link_type,
            weight=weight,
        )
        return await self._create_link(link, project_id, alias_id)

    async def link_relationship_evidence(
        self,
        project_id: str,
        user_id: str,
        *,
        relationship_id: str,
        evidence_id: str,
        link_type: EvidenceLinkType = EvidenceLinkType.SUPPORTS,
        weight=None,
    ) -> NovelRelationshipEvidence:
        """Associate a relationship assertion with an evidence item (idempotent)."""
        await self._ensure_project_owner(project_id, user_id)
        self._validate_link(link_type, weight)
        await self._require_live_evidence(project_id, evidence_id)
        relationship = await self.db_ops.get_novel_relationship(relationship_id, project_id)
        if relationship is None:
            raise NovelRelationshipNotFoundException(relationship_id)
        link = NovelRelationshipEvidence(
            project_id=project_id,
            relationship_id=relationship_id,
            evidence_id=evidence_id,
            link_type=link_type,
            weight=weight,
        )
        return await self._create_link(link, project_id, relationship_id)

    async def list_links_by_evidence(self, project_id: str, user_id: str, evidence_id: str):
        """Return every association pointing at ``evidence_id`` in the project."""
        await self._ensure_project_owner(project_id, user_id)
        await self._require_live_evidence(project_id, evidence_id)
        return await self.db_ops.list_links_by_evidence(evidence_id, project_id)

    async def list_links_by_target(self, project_id: str, user_id: str, target_id: str):
        """Return every association whose target (entity/alias/relationship) is ``target_id``."""
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_links_by_target(target_id, project_id)

    async def unlink_evidence(self, project_id: str, user_id: str, link_id: str) -> None:
        """Delete only the association row; evidence and knowledge rows survive (§5.3)."""
        await self._ensure_project_owner(project_id, user_id)
        deleted = await self.db_ops.delete_link(link_id, project_id)
        if not deleted:
            raise NovelEvidenceLinkNotFoundException(link_id)


novel_evidence_service = NovelEvidenceService()
