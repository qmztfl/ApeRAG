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

"""Chapter knowledge extraction service (M2.4.1).

Pipeline (one :class:`ChapterRevision` in, candidate knowledge out):

1. validate the project / chapter / revision ownership chain;
2. load the revision body from the content store;
3. short-circuit an empty body (no LLM call, no write);
4. call the project's completion model with the extraction prompt;
5. parse + validate the structured output and locate every evidence quote in
   the body (:mod:`aperag.novel.knowledge_extraction`);
6. persist the result as **candidates** through the existing M2.3 services and
   repositories:
   evidence first (revision-scoped), then entities, aliases and relationships,
   then the evidence links.

Design decisions worth keeping in mind:

- **Nothing unvalidated is written.** Steps 4-5 run to completion before the
  first write, so a format error, a hallucinated quote or an invalid
  relationship leaves the database untouched.
- **AI output never overwrites formal knowledge.** Every created row is
  ``review_status = CANDIDATE`` / ``analysis_source = AI_EXTRACTED``; no entity
  merge is performed here.
- **Idempotent per revision.** Evidence reuses the existing natural key,
  aliases reuse the ACTIVE alias of the same entity/type, relationships reuse
  the existing ACTIVE assertion (``assertion_key``), and an entity is reused
  only when it is already linked to evidence *of this very revision*. Re-running
  the same revision therefore creates no duplicates, while another revision
  never silently adopts this revision's entities (the two results stay
  isolated and no identity decision is made from a name match alone).
- **One transaction.** The service uses a single session for every write; the
  Celery task commits once on success and rolls back on failure
  (:func:`run_extraction_task_body`).

M2.7.2 splits the pipeline into :meth:`NovelKnowledgeExtractionService.prepare_extraction`
(reads), :meth:`NovelKnowledgeExtractionService.generate_plan` (the model call,
outside any database transaction) and
:meth:`NovelKnowledgeExtractionService.persist_extraction_plan` (writes), so the
run-managed worker can commit the knowledge rows together with the run state
without ever holding a transaction across the LLM call.
"""

import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.config import get_async_session
from aperag.db.models import random_id
from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelEntityAliasConflictException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelRevisionNotFoundException,
    ValidationException,
)
from aperag.novel.content_store import NovelContentStore, novel_content_store
from aperag.novel.knowledge_extraction import (
    ExtractionPlan,
    ExtractionValidationError,
    PlanAlias,
    PlanEntity,
    build_extraction_plan,
    build_extraction_prompt,
    extraction_plan_stats,
    parse_extraction_response,
)
from aperag.novel.knowledge_models import (
    AnalysisSource,
    AssertionState,
    KnowledgeReviewStatus,
    NovelEntity,
    NovelEntityAlias,
)
from aperag.schema.utils import parseCollectionConfig
from aperag.service.novel_entity_alias_service import NovelEntityAliasService
from aperag.service.novel_entity_service import NovelEntityService
from aperag.service.novel_evidence_service import NovelEvidenceService
from aperag.service.novel_relationship_service import NovelRelationshipService

logger = logging.getLogger(__name__)

#: Execution states of one extraction run.
EXTRACTION_STATUS_COMPLETED = "completed"
EXTRACTION_STATUS_EMPTY = "empty"
EXTRACTION_STATUS_FAILED = "failed"

#: Machine-readable failure codes stored on a failed execution.
EXTRACTION_ERROR_LLM_CALL = "llm_call_failed"
EXTRACTION_ERROR_INVALID_OUTPUT = "invalid_llm_output"

#: The dedicated collection is the only source of the project's LLM settings.
DEFAULT_TEMPERATURE = 0.1


@dataclass
class ExtractionExecution:
    """Traceable result of one extraction run.

    ``status`` is one of the ``EXTRACTION_STATUS_*`` constants. Counters are
    only meaningful for ``completed`` runs; ``error_code`` / ``error`` are only
    set for ``failed`` runs. ``analysis_run_id`` is stamped on every evidence row
    written by the run so a later audit can trace a row back to its execution.
    """

    project_id: str
    chapter_id: str
    revision_id: str
    analysis_run_id: str
    status: str
    error_code: Optional[str] = None
    error: Optional[str] = None
    evidence_created: int = 0
    evidence_reused: int = 0
    entities_created: int = 0
    entities_reused: int = 0
    aliases_created: int = 0
    aliases_reused: int = 0
    relationships_created: int = 0
    relationships_reused: int = 0
    evidence_links: int = 0

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["success"] = self.status == EXTRACTION_STATUS_COMPLETED
        return payload


@dataclass
class _PersistStats:
    evidence_created: int = 0
    evidence_reused: int = 0
    entities_created: int = 0
    entities_reused: int = 0
    aliases_created: int = 0
    aliases_reused: int = 0
    relationships_created: int = 0
    relationships_reused: int = 0
    evidence_links: int = 0
    entity_ids: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, int]:
        """Counters only (the internal id map is not part of the public result)."""
        return {key: value for key, value in asdict(self).items() if key != "entity_ids"}


#: Status of :meth:`NovelKnowledgeExtractionService.prepare_extraction`.
EXTRACTION_PREPARATION_READY = "ready"
EXTRACTION_PREPARATION_EMPTY = "empty"


@dataclass
class ExtractionPreparation:
    """Read-only preparation of one extraction (no LLM call, no write).

    Holds primitives only (never ORM instances) so it stays valid after the
    read transaction has been closed, which is what lets the run-managed
    worker call the model without holding a database transaction.
    """

    status: str
    content: str = ""
    chapter_title: str = ""
    chapter_id: str = ""
    revision_id: str = ""
    completion: Any = None
    model_snapshot: Optional[Dict[str, Any]] = None
    provider_snapshot: Optional[Dict[str, Any]] = None


@dataclass
class ExtractionPlanResult:
    """Outcome of :meth:`NovelKnowledgeExtractionService.generate_plan`."""

    plan: Optional[ExtractionPlan] = None
    error_code: Optional[str] = None
    error: Optional[str] = None

    @property
    def failed(self) -> bool:
        return self.error_code is not None


class NovelKnowledgeExtractionService:
    """Extract chapter knowledge into CANDIDATE rows.

    ``completion_service`` is an injection hook: production code resolves the
    project's completion model from its dedicated collection, while tests pass
    a controllable stand-in exposing ``async agenerate(history, prompt)``.
    """

    def __init__(
        self,
        session: AsyncSession = None,
        content_store: Optional[NovelContentStore] = None,
        completion_service: Optional[Any] = None,
    ):
        self._session = session
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)
        self.content_store = content_store or novel_content_store
        self.completion_service = completion_service

    # ------------------------------------------------------------------ #
    # Public entry point
    # ------------------------------------------------------------------ #
    async def extract_chapter_knowledge(
        self,
        project_id: str,
        chapter_id: str,
        revision_id: str,
        user_id: str,
        *,
        llm_config: Optional[dict] = None,
        analysis_run_id: Optional[str] = None,
    ) -> ExtractionExecution:
        """Extract knowledge from one chapter revision.

        Raises the usual novel ownership/validation exceptions (project, chapter
        or revision not found, missing body, no completion model configured).
        LLM failures and invalid model output are reported as a ``failed``
        execution instead of raising, so the caller always gets a traceable
        result; persistence failures propagate so the transaction can roll back.
        """
        if self._session is not None:
            return await self._extract(
                self._session,
                project_id,
                chapter_id,
                revision_id,
                user_id,
                llm_config=llm_config,
                analysis_run_id=analysis_run_id,
            )

        # Standalone call: own the transaction so a multi-step write is atomic.
        async for session in get_async_session():
            try:
                execution = await self._extract(
                    session,
                    project_id,
                    chapter_id,
                    revision_id,
                    user_id,
                    llm_config=llm_config,
                    analysis_run_id=analysis_run_id,
                )
            except Exception:
                await session.rollback()
                raise
            if execution.status == EXTRACTION_STATUS_COMPLETED:
                await session.commit()
            return execution

    # ------------------------------------------------------------------ #
    # Pipeline
    # ------------------------------------------------------------------ #
    async def _extract(
        self,
        session: AsyncSession,
        project_id: str,
        chapter_id: str,
        revision_id: str,
        user_id: str,
        *,
        llm_config: Optional[dict],
        analysis_run_id: Optional[str],
    ) -> ExtractionExecution:
        db_ops = AsyncDatabaseOps(session)
        run_id = analysis_run_id or ("nka" + random_id())

        execution = ExtractionExecution(
            project_id=project_id,
            chapter_id=chapter_id,
            revision_id=revision_id,
            analysis_run_id=run_id,
            status=EXTRACTION_STATUS_EMPTY,
        )

        # 1-4. Ownership chain, body and completion model (no LLM call, no write).
        preparation = await self.prepare_extraction(project_id, chapter_id, revision_id, user_id, llm_config=llm_config)
        if preparation.status == EXTRACTION_PREPARATION_EMPTY:
            logger.info("chapter %s revision %s is empty; nothing to extract", chapter_id, revision_id)
            return execution

        # 5. Call the model and validate before writing anything.
        generated = await self.generate_plan(preparation)
        if generated.failed:
            execution.status = EXTRACTION_STATUS_FAILED
            execution.error_code = generated.error_code
            execution.error = generated.error
            return execution

        # 6. Persist as candidates.
        stats = await self._persist_plan(
            session=session,
            db_ops=db_ops,
            project_id=project_id,
            chapter_id=chapter_id,
            revision_id=revision_id,
            user_id=user_id,
            run_id=run_id,
            plan=generated.plan,
        )

        execution.status = EXTRACTION_STATUS_COMPLETED
        execution.evidence_created = stats.evidence_created
        execution.evidence_reused = stats.evidence_reused
        execution.entities_created = stats.entities_created
        execution.entities_reused = stats.entities_reused
        execution.aliases_created = stats.aliases_created
        execution.aliases_reused = stats.aliases_reused
        execution.relationships_created = stats.relationships_created
        execution.relationships_reused = stats.relationships_reused
        execution.evidence_links = stats.evidence_links
        return execution

    async def prepare_extraction(
        self,
        project_id: str,
        chapter_id: str,
        revision_id: str,
        user_id: str,
        *,
        llm_config: Optional[dict] = None,
    ) -> ExtractionPreparation:
        """Steps 1-4 of the pipeline: ownership, body and completion model.

        Performs reads only, so a caller that separates the model call from the
        database write (the M2.7.2 run worker) can close the read transaction
        before invoking the model. Raises the usual ownership/validation
        exceptions; an empty body is reported through ``status`` instead.
        """
        db_ops = self.db_ops

        project = await db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)
        chapter = await db_ops.get_novel_chapter(chapter_id, project_id)
        if chapter is None:
            raise NovelChapterNotFoundException(chapter_id)
        revision = await db_ops.get_chapter_revision(revision_id)
        if revision is None or revision.chapter_id != chapter_id:
            raise NovelRevisionNotFoundException(revision_id)

        content = await self.content_store.load_content(revision.content_path)
        if content is None:
            raise NovelInvalidOperationException("revision content is not available", {"revision_id": revision_id})

        preparation = ExtractionPreparation(
            status=EXTRACTION_PREPARATION_EMPTY,
            content=content,
            chapter_title=chapter.title,
            chapter_id=chapter_id,
            revision_id=revision_id,
        )
        if not content.strip():
            return preparation

        completion, model_snapshot, provider_snapshot = await self._resolve_completion_service(
            db_ops, project, user_id, llm_config
        )
        preparation.status = EXTRACTION_PREPARATION_READY
        preparation.completion = completion
        preparation.model_snapshot = model_snapshot
        preparation.provider_snapshot = provider_snapshot
        return preparation

    async def generate_plan(self, preparation: ExtractionPreparation) -> ExtractionPlanResult:
        """Step 5: call the completion model and validate its output.

        Holds no database transaction: the caller is expected to have finished
        all reads before calling this. Failures are returned, never raised.
        """
        prompt = build_extraction_prompt(preparation.chapter_title, preparation.content)
        try:
            raw = await preparation.completion.agenerate(history=[], prompt=prompt)
        except Exception as exc:  # noqa: BLE001 - reported through the result
            logger.warning("knowledge extraction LLM call failed for revision %s: %s", preparation.revision_id, exc)
            return ExtractionPlanResult(error_code=EXTRACTION_ERROR_LLM_CALL, error=str(exc))

        try:
            output = parse_extraction_response(raw)
            plan = build_extraction_plan(output, preparation.content)
        except ExtractionValidationError as exc:
            logger.warning("knowledge extraction output rejected for revision %s: %s", preparation.revision_id, exc)
            return ExtractionPlanResult(error_code=EXTRACTION_ERROR_INVALID_OUTPUT, error=str(exc))

        logger.info(
            "knowledge extraction plan for revision %s: %s", preparation.revision_id, extraction_plan_stats(plan)
        )
        return ExtractionPlanResult(plan=plan)

    async def persist_extraction_plan(
        self,
        *,
        project_id: str,
        chapter_id: str,
        revision_id: str,
        user_id: str,
        run_id: str,
        plan: ExtractionPlan,
    ) -> Dict[str, int]:
        """Persist a validated plan through the existing M2.3 services.

        Must be called with an injected session so the caller owns the
        transaction (the run worker commits the knowledge rows and the run's
        ``SUCCEEDED`` state together).
        """
        if self._session is None:
            raise RuntimeError("persist_extraction_plan requires a session-bound service")
        stats = await self._persist_plan(
            session=self._session,
            db_ops=AsyncDatabaseOps(self._session),
            project_id=project_id,
            chapter_id=chapter_id,
            revision_id=revision_id,
            user_id=user_id,
            run_id=run_id,
            plan=plan,
        )
        return stats.to_dict()

    async def _persist_plan(
        self,
        *,
        session: AsyncSession,
        db_ops: AsyncDatabaseOps,
        project_id: str,
        chapter_id: str,
        revision_id: str,
        user_id: str,
        run_id: str,
        plan: ExtractionPlan,
    ) -> _PersistStats:
        stats = _PersistStats()
        evidence_service = NovelEvidenceService(session=session)
        entity_service = NovelEntityService(session=session)
        alias_service = NovelEntityAliasService(session=session)
        relationship_service = NovelRelationshipService(session=session)

        # 1. Evidence: natural-key idempotent, always scoped to this revision.
        prior_evidence = await evidence_service.list_evidence_by_revision(project_id, user_id, revision_id)
        known_evidence_ids = {item.id for item in prior_evidence}
        evidence_by_key = {}
        for item in plan.evidence:
            evidence = await evidence_service.create_evidence(
                project_id,
                user_id,
                evidence_type=item.evidence_type,
                analysis_source=AnalysisSource.AI_EXTRACTED,
                chapter_id=chapter_id,
                revision_id=revision_id,
                quote=item.quote,
                span_start=item.span_start,
                span_end=item.span_end,
                analysis_run_id=run_id,
            )
            evidence_by_key[item.key] = evidence
            if evidence.id in known_evidence_ids:
                stats.evidence_reused += 1
            else:
                known_evidence_ids.add(evidence.id)
                stats.evidence_created += 1

        # 2. Entities: reuse only a candidate already anchored to THIS revision.
        entities_by_key = {}
        for item in plan.entities:
            entity = await self._resolve_entity_candidate(
                db_ops=db_ops,
                entity_service=entity_service,
                project_id=project_id,
                user_id=user_id,
                revision_evidence_ids=known_evidence_ids,
                claimed_entity_ids={entity.id for entity in entities_by_key.values()},
                item=item,
            )
            if entity is not None:
                stats.entities_reused += 1
            else:
                entity = await entity_service.create_entity(
                    project_id,
                    user_id,
                    entity_type=item.entity_type,
                    name=item.name,
                    description=item.description,
                    analysis_source=AnalysisSource.AI_EXTRACTED,
                    confidence=item.confidence,
                    review_status=KnowledgeReviewStatus.CANDIDATE,
                )
                stats.entities_created += 1
            entities_by_key[item.key] = entity
            for evidence_key in item.evidence_keys:
                await evidence_service.link_entity_evidence(
                    project_id,
                    user_id,
                    entity_id=entity.id,
                    evidence_id=evidence_by_key[evidence_key].id,
                )
                stats.evidence_links += 1

        # 3. Aliases: reuse the ACTIVE alias of the same entity / type / text.
        for item in plan.aliases:
            entity = entities_by_key[item.entity_key]
            alias = await self._find_alias_candidate(
                alias_service=alias_service,
                project_id=project_id,
                user_id=user_id,
                entity_id=entity.id,
                item=item,
            )
            if alias is not None:
                stats.aliases_reused += 1
            else:
                try:
                    alias = await alias_service.create_alias(
                        project_id,
                        user_id,
                        entity_id=entity.id,
                        alias_type=item.alias_type,
                        alias_text=item.alias_text,
                        description=item.description,
                    )
                    stats.aliases_created += 1
                except NovelEntityAliasConflictException:
                    # Lost a race against a concurrent run of the same revision.
                    alias = await self._find_alias_candidate(
                        alias_service=alias_service,
                        project_id=project_id,
                        user_id=user_id,
                        entity_id=entity.id,
                        item=item,
                    )
                    if alias is None:
                        raise
                    stats.aliases_reused += 1
            for evidence_key in item.evidence_keys:
                await evidence_service.link_alias_evidence(
                    project_id,
                    user_id,
                    alias_id=alias.id,
                    evidence_id=evidence_by_key[evidence_key].id,
                )
                stats.evidence_links += 1

        # 4. Relationships: idempotent through the deterministic assertion key.
        prior_relationships = await relationship_service.list_relationships(
            project_id, user_id, state=AssertionState.ACTIVE
        )
        known_relationship_ids = {item.id for item in prior_relationships}
        for item in plan.relationships:
            source = entities_by_key[item.source_entity_key]
            target = entities_by_key[item.target_entity_key]
            relationship = await relationship_service.create_relationship(
                project_id,
                user_id,
                relationship_type=item.relationship_type,
                source_entity_id=source.id,
                target_entity_id=target.id,
                is_directed=item.is_directed,
                description=item.description,
                analysis_source=AnalysisSource.AI_EXTRACTED,
                confidence=item.confidence,
                review_status=KnowledgeReviewStatus.CANDIDATE,
                narrative_from_chapter_id=chapter_id,
                narrative_from_revision_id=revision_id,
            )
            if relationship.id in known_relationship_ids:
                stats.relationships_reused += 1
            else:
                known_relationship_ids.add(relationship.id)
                stats.relationships_created += 1
            for evidence_key in item.evidence_keys:
                await evidence_service.link_relationship_evidence(
                    project_id,
                    user_id,
                    relationship_id=relationship.id,
                    evidence_id=evidence_by_key[evidence_key].id,
                )
                stats.evidence_links += 1

        return stats

    async def _resolve_entity_candidate(
        self,
        *,
        db_ops: AsyncDatabaseOps,
        entity_service: NovelEntityService,
        project_id: str,
        user_id: str,
        revision_evidence_ids: set,
        claimed_entity_ids: set,
        item: PlanEntity,
    ) -> Optional[NovelEntity]:
        """Return an entity of this revision with the same name, if one exists.

        A name match alone never implies identity (§6.5): the candidate must be
        linked to evidence that belongs to *this* revision. That makes a repeated
        run of the same revision idempotent without merging entities across
        revisions or projects. ``claimed_entity_ids`` prevents two entity keys of
        the same run from collapsing into one row.
        """
        candidates = await entity_service.find_entity_candidates_by_name(project_id, user_id, item.name)
        for candidate in candidates:
            if candidate.id in claimed_entity_ids:
                continue
            links = await db_ops.list_links_by_target(candidate.id, project_id)
            if any(link.evidence_id in revision_evidence_ids for link in links):
                return candidate
        return None

    async def _find_alias_candidate(
        self,
        *,
        alias_service: NovelEntityAliasService,
        project_id: str,
        user_id: str,
        entity_id: str,
        item: PlanAlias,
    ) -> Optional[NovelEntityAlias]:
        """Return the ACTIVE alias of ``entity_id`` matching the item, if any."""
        candidates = await alias_service.find_active_alias_candidates(project_id, user_id, item.alias_text)
        for candidate in candidates:
            if candidate.entity_id == entity_id and candidate.alias_type == item.alias_type:
                return candidate
        return None

    # ------------------------------------------------------------------ #
    # LLM resolution
    # ------------------------------------------------------------------ #
    async def _resolve_completion_service(
        self, db_ops: AsyncDatabaseOps, project, user_id: str, llm_config: Optional[dict]
    ):
        """Resolve the completion model and the non-secret configuration snapshot.

        Returns ``(completion, model_snapshot, provider_snapshot)``. The
        snapshots deliberately contain no API key, secret or base URL: they are
        persisted on the extraction run for traceability only.
        """
        if self.completion_service is not None:
            return self.completion_service, None, None

        config = llm_config or await self._project_llm_config(db_ops, project)
        provider_name = config.get("model_service_provider")
        model_name = config.get("model")
        custom_llm_provider = config.get("custom_llm_provider")
        if not provider_name or not model_name or not custom_llm_provider:
            raise ValidationException(
                "completion model is not fully configured",
                {
                    "model_service_provider": provider_name,
                    "model": model_name,
                    "custom_llm_provider": custom_llm_provider,
                },
            )

        api_key = await db_ops.query_provider_api_key(provider_name, user_id)
        if not api_key:
            raise ValidationException("api key not found for the completion provider", {"provider": provider_name})
        provider = await db_ops.query_llm_provider_by_name(provider_name)
        if provider is None or not provider.base_url:
            raise ValidationException("completion provider base url is not configured", {"provider": provider_name})

        temperature = config.get("temperature")
        # Imported lazily: ``aperag.llm`` configures the LiteLLM cache at import
        # time, which an injected (test) completion service does not need.
        from aperag.llm.completion.completion_service import CompletionService

        completion = CompletionService(
            provider=custom_llm_provider,
            model=model_name,
            base_url=provider.base_url,
            api_key=api_key,
            temperature=DEFAULT_TEMPERATURE if temperature is None else float(temperature),
            max_tokens=config.get("max_tokens"),
        )
        model_snapshot = {
            "provider": provider_name,
            "model": model_name,
            "temperature": DEFAULT_TEMPERATURE if temperature is None else float(temperature),
            "max_tokens": config.get("max_tokens"),
        }
        provider_snapshot = {"provider": provider_name, "custom_llm_provider": custom_llm_provider}
        return completion, model_snapshot, provider_snapshot

    async def _project_llm_config(self, db_ops: AsyncDatabaseOps, project) -> Dict[str, Any]:
        """Read the completion settings of the project's dedicated collection."""
        if not project.collection_id:
            raise ValidationException(
                "novel project has no dedicated collection to resolve a completion model from",
                {"project_id": project.id},
            )
        collection = await db_ops.query_collection(project.user_id, project.collection_id)
        if collection is None:
            raise ValidationException("novel project collection not found", {"collection_id": project.collection_id})
        try:
            collection_config = parseCollectionConfig(collection.config or "{}")
        except ValueError as exc:
            raise ValidationException(
                "collection config cannot be parsed", {"collection_id": collection.id, "reason": str(exc)}
            ) from exc
        completion = collection_config.completion
        if completion is None:
            raise ValidationException("collection has no completion model configured", {"collection_id": collection.id})
        return completion.model_dump()


async def run_extraction_task_body(
    session: AsyncSession,
    *,
    project_id: str,
    chapter_id: str,
    revision_id: str,
    user_id: str,
    llm_config: Optional[dict] = None,
    analysis_run_id: Optional[str] = None,
    content_store: Optional[NovelContentStore] = None,
    completion_service: Optional[Any] = None,
) -> Dict[str, Any]:
    """Task body shared by the Celery entry point and the tests.

    Owns the transaction boundary for one extraction run: commit on success,
    roll back and re-raise on an unexpected (e.g. database) failure. LLM and
    model-output failures are returned as an explicit ``failed`` payload.
    ``content_store`` / ``completion_service`` are optional injection hooks.
    """
    service = NovelKnowledgeExtractionService(
        session=session, content_store=content_store, completion_service=completion_service
    )
    try:
        execution = await service.extract_chapter_knowledge(
            project_id,
            chapter_id,
            revision_id,
            user_id,
            llm_config=llm_config,
            analysis_run_id=analysis_run_id,
        )
    except Exception:
        await session.rollback()
        raise
    if execution.status == EXTRACTION_STATUS_COMPLETED:
        await session.commit()
    return execution.to_dict()


novel_knowledge_extraction_service = NovelKnowledgeExtractionService()
