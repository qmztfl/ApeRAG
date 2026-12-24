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

"""Knowledge extraction run management (M2.7.2).

This service is the single owner of the extraction-run state machine; the
Celery task and the HTTP API both go through it.

State machine (transitions only happen in repository CAS statements)::

    PENDING --claim--> RUNNING --finalize--> SUCCEEDED
       |                  |  \\--fail-------> FAILED --explicit retry--> PENDING
       |                  \\--lease expiry--> PENDING (attempt left) / FAILED
       \\--superseded before start--> CANCELLED --explicit retry--> PENDING

Guarantees:

- **Idempotency is business-level, not Celery-level.** A run is keyed by
  ``idempotency_key = sha256(project|chapter|revision|prompt_version|config)``
  with a permanent unique constraint, so repeating a request for the same
  configuration returns the existing row (a succeeded run is never sent to the
  model twice) while a different prompt version gets its own row. Concurrent
  *different* configurations for one revision are rejected by the partial
  unique active index, and a queued (never started) run is cancelled when a
  newer configuration supersedes it.
- **One winner per claim.** ``PENDING -> RUNNING`` is a conditional update, so
  duplicate Celery deliveries cannot both process the run.
- **Fencing.** The lease owner is a random token; finalize and fail only apply
  while that token still owns a live lease. A worker whose lease expired (and
  was reclaimed) can therefore never commit knowledge or overwrite the new
  worker's result.
- **Bounded work.** Batch extraction has a hard limit, and Beat recovery only
  re-dispatches a bounded number of expired / stale runs instead of mass
  re-queuing everything.
- **No transaction spans the model call.** Preparation (reads) and the LLM call
  are separated from the persistence transaction, which writes the knowledge
  plan and the ``SUCCEEDED`` state together.
"""

import asyncio
import contextlib
import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelExtractionRunNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelRevisionNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_extraction import (
    PROMPT_VERSION_CONTEXT,
    SUPPORTED_PROMPT_VERSIONS,
    ExtractionValidationError,
)
from aperag.novel.knowledge_models import ExtractionRunStatus, NovelKnowledgeExtractionRun
from aperag.novel.knowledge_segmentation import SegmentationConfig
from aperag.novel.repositories import (
    EXTRACTION_RUN_FINALIZE_LEASE_LOST,
    EXTRACTION_RUN_FINALIZE_SUCCEEDED,
)
from aperag.service.novel_knowledge_extraction_service import (
    EXTRACTION_ERROR_INVALID_OUTPUT,
    EXTRACTION_PREPARATION_EMPTY,
    EXTRACTION_STATUS_COMPLETED,
    EXTRACTION_STATUS_EMPTY,
    NovelKnowledgeExtractionService,
)
from aperag.utils.utils import utc_now

logger = logging.getLogger(__name__)

#: Prompt version recorded on a run when the caller does not pick one. ``v2``
#: is the context-aware prompt (whole-chapter for short chapters, segmented for
#: long ones); ``v1`` remains available as the legacy whole-chapter prompt.
DEFAULT_PROMPT_VERSION = PROMPT_VERSION_CONTEXT

#: Worker lease; also the grace period before a crashed run may be reclaimed.
DEFAULT_LEASE_SECONDS = 900

#: How often the worker refreshes its lease while a model call is in flight.
DEFAULT_LEASE_HEARTBEAT_SECONDS = 120.0

#: Hard limits for batch extraction (never create an unbounded amount of work).
MAX_BATCH_CHAPTERS = 50
DEFAULT_BATCH_LIMIT = 20

#: Attempt budget of one run row (claim increments ``attempt``).
MAX_ATTEMPTS = 3

#: A PENDING run older than this without being claimed is treated as a lost
#: dispatch and re-published by Beat (bounded).
STALE_PENDING_GRACE = timedelta(minutes=10)

#: Maximum number of runs the Beat recovery pass touches per invocation.
DEFAULT_RECOVERY_BATCH = 20

RUNS_MAX_PAGE_SIZE = 100
RUNS_DEFAULT_PAGE_SIZE = 20

#: Machine-readable failure code when preparation (ownership / config) fails.
EXTRACTION_ERROR_PREPARE = "prepare_failed"

#: Stable fingerprint of all non-prompt extraction configuration. It is part of
#: the idempotency key; bump it whenever a configuration change must invalidate
#: previously succeeded runs.
EXTRACTION_CONFIG_FINGERPRINT = "m2.7.3-default"

#: Fingerprint used when a project has no segmentation settings (the defaults).
DEFAULT_CONFIG_FINGERPRINT = f"{EXTRACTION_CONFIG_FINGERPRINT}|{SegmentationConfig().fingerprint()}"

_PROMPT_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def normalize_prompt_version(value: Optional[str]) -> str:
    """Return a supported prompt version (``v2`` when omitted)."""
    if value is None:
        return DEFAULT_PROMPT_VERSION
    if not isinstance(value, str) or not _PROMPT_VERSION_PATTERN.match(value.strip()):
        raise ValidationException("invalid prompt_version", {"prompt_version": value})
    normalized = value.strip()
    if normalized not in SUPPORTED_PROMPT_VERSIONS:
        raise ValidationException(
            "unsupported prompt_version",
            {"prompt_version": value, "supported": sorted(SUPPORTED_PROMPT_VERSIONS)},
        )
    return normalized


def extraction_idempotency_key(
    project_id: str,
    chapter_id: str,
    revision_id: str,
    prompt_version: str,
    config_fingerprint: Optional[str] = None,
) -> str:
    """Stable key of one extraction configuration of one revision.

    ``config_fingerprint`` carries the segmentation thresholds (and any other
    configuration that changes what the model sees), so changing them produces
    a different key instead of silently reusing an old result.
    """
    fingerprint = config_fingerprint or DEFAULT_CONFIG_FINGERPRINT
    raw = f"{project_id}|{chapter_id}|{revision_id}|{prompt_version}|{fingerprint}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _segmentation_fingerprint(settings: Optional[dict]) -> str:
    return f"{EXTRACTION_CONFIG_FINGERPRINT}|{SegmentationConfig.from_settings(settings).fingerprint()}"


def _dispatch_extraction_run(run_id: str) -> None:
    """Publish one extraction run to Celery (best effort, post-commit).

    A broker failure must not roll back the run row: the run stays ``PENDING``
    and the Beat recovery pass re-dispatches it later.
    """
    try:
        from config.celery_tasks import extract_novel_chapter_knowledge_task

        extract_novel_chapter_knowledge_task.apply_async(args=[run_id], retry=False)
    except Exception as exc:  # noqa: BLE001 - dispatch is fire-and-forget
        logger.warning("could not dispatch novel knowledge extraction run %s: %s", run_id, exc)


@dataclass
class ExtractionRunRequest:
    """Outcome of a single-chapter extraction request."""

    run: NovelKnowledgeExtractionRun
    created: bool


@dataclass
class BatchExtractionSkip:
    """One chapter the batch request did not queue, and why."""

    chapter_id: str
    revision_id: Optional[str]
    reason: str


@dataclass
class BatchExtractionResult:
    """Summary of a project-wide extraction request."""

    runs: List[NovelKnowledgeExtractionRun] = field(default_factory=list)
    skipped: List[BatchExtractionSkip] = field(default_factory=list)
    requested: int = 0
    limit: int = 0
    limited: bool = False
    created: int = 0
    reused: int = 0


@dataclass
class ExtractionRunPage:
    runs: List[NovelKnowledgeExtractionRun]
    total: int
    page: int
    page_size: int


class NovelKnowledgeExtractionRunService:
    """Create, query and execute persisted knowledge-extraction runs."""

    def __init__(
        self,
        session: AsyncSession = None,
        *,
        content_store=None,
        completion_service=None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        lease_heartbeat_seconds: float = DEFAULT_LEASE_HEARTBEAT_SECONDS,
    ):
        self._session = session
        self.db_ops = async_db_ops if session is None else AsyncDatabaseOps(session)
        self.content_store = content_store
        self.completion_service = completion_service
        self.lease_seconds = lease_seconds
        self.lease_heartbeat_seconds = lease_heartbeat_seconds

    # ------------------------------------------------------------------ #
    # Request paths (API)
    # ------------------------------------------------------------------ #
    async def request_chapter_extraction(
        self,
        project_id: str,
        chapter_id: str,
        user_id: str,
        *,
        revision_id: Optional[str] = None,
        prompt_version: Optional[str] = None,
    ) -> ExtractionRunRequest:
        """Create (or reuse) the run of one chapter revision and dispatch it.

        ``revision_id`` defaults to the chapter's current revision. Repeating a
        request with the same configuration reuses the row; a failed / cancelled
        row is explicitly requeued; a succeeded row is returned untouched so the
        model is never called twice for the same configuration.
        """
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)
        chapter = await self.db_ops.get_novel_chapter(chapter_id, project_id)
        if chapter is None:
            raise NovelChapterNotFoundException(chapter_id)

        target_revision_id = revision_id or chapter.current_revision_id
        if not target_revision_id:
            raise NovelInvalidOperationException(
                "chapter has no revision to extract",
                {"chapter_id": chapter_id, "reason": "no_body"},
            )
        revision = await self.db_ops.get_chapter_revision(target_revision_id)
        if revision is None or revision.chapter_id != chapter_id:
            raise NovelRevisionNotFoundException(target_revision_id)

        version = normalize_prompt_version(prompt_version)
        key = extraction_idempotency_key(
            project_id,
            chapter_id,
            target_revision_id,
            version,
            config_fingerprint=_segmentation_fingerprint(getattr(project, "settings", None)),
        )

        existing = await self.db_ops.get_extraction_run_by_idempotency_key(project_id, key)
        if existing is not None:
            return await self._reuse_or_requeue(existing, project_id)

        active = await self.db_ops.find_active_extraction_run(project_id, chapter_id, target_revision_id)
        if active is not None:
            if active.status == ExtractionRunStatus.PENDING:
                # A queued run with another configuration is superseded before it
                # started; cancelling it keeps the one-active-run invariant.
                cancelled = await self.db_ops.cancel_extraction_run(
                    active.id, project_id, reason=f"superseded by extraction configuration {version}"
                )
                if cancelled is None:
                    # Lost the race: the queued run was claimed in the meantime.
                    raise self._run_in_progress(chapter_id, target_revision_id, active.id)
            else:
                raise self._run_in_progress(chapter_id, target_revision_id, active.id)

        run = NovelKnowledgeExtractionRun(
            project_id=project_id,
            chapter_id=chapter_id,
            revision_id=target_revision_id,
            status=ExtractionRunStatus.PENDING,
            attempt=0,
            max_attempts=MAX_ATTEMPTS,
            idempotency_key=key,
            prompt_version=version,
            created_by=user_id,
        )
        created = await self.db_ops.create_extraction_run(run)
        if created is None:
            existing = await self.db_ops.get_extraction_run_by_idempotency_key(project_id, key)
            if existing is not None:
                return ExtractionRunRequest(existing, created=False)
            active = await self.db_ops.find_active_extraction_run(project_id, chapter_id, target_revision_id)
            raise self._run_in_progress(chapter_id, target_revision_id, getattr(active, "id", None))

        _dispatch_extraction_run(created.id)
        return ExtractionRunRequest(created, created=True)

    async def request_project_extraction(
        self,
        project_id: str,
        user_id: str,
        *,
        chapter_ids: Optional[List[str]] = None,
        limit: Optional[int] = None,
        prompt_version: Optional[str] = None,
    ) -> BatchExtractionResult:
        """Queue extraction for a bounded set of chapters.

        Without ``chapter_ids`` only chapters that have a body are considered,
        oldest chapter order first. An explicit list is validated against the
        project and refused (not silently truncated) when it exceeds ``limit``.
        """
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)
        version = normalize_prompt_version(prompt_version)
        bounded_limit = self._normalize_limit(limit)
        result = BatchExtractionResult(limit=bounded_limit)

        if chapter_ids:
            unique_ids = list(dict.fromkeys(chapter_ids))
            if len(unique_ids) > bounded_limit:
                raise ValidationException(
                    "too many chapters requested",
                    {"requested": len(unique_ids), "max": bounded_limit},
                )
            chapters = []
            for chapter_id in unique_ids:
                chapter = await self.db_ops.get_novel_chapter(chapter_id, project_id)
                if chapter is None:
                    raise NovelChapterNotFoundException(chapter_id)
                chapters.append(chapter)
        else:
            chapters, total = await self.db_ops.list_project_chapters_with_body(project_id, limit=bounded_limit + 1)
            result.limited = total > bounded_limit
            chapters = chapters[:bounded_limit]

        result.requested = len(chapters)
        for chapter in chapters:
            if not chapter.current_revision_id:
                result.skipped.append(BatchExtractionSkip(chapter.id, None, "no_body"))
                continue
            try:
                request = await self.request_chapter_extraction(
                    project_id,
                    chapter.id,
                    user_id,
                    revision_id=chapter.current_revision_id,
                    prompt_version=version,
                )
            except NovelInvalidOperationException as exc:
                reason = (exc.details or {}).get("reason", "not_extractable")
                result.skipped.append(BatchExtractionSkip(chapter.id, chapter.current_revision_id, reason))
                continue
            if not request.created and request.run.status == ExtractionRunStatus.SUCCEEDED:
                result.reused += 1
                result.skipped.append(BatchExtractionSkip(chapter.id, request.run.revision_id, "already_succeeded"))
                continue
            result.runs.append(request.run)
            if request.created:
                result.created += 1
            else:
                result.reused += 1
        return result

    async def list_runs(
        self,
        project_id: str,
        user_id: str,
        *,
        chapter_id: Optional[str] = None,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = RUNS_DEFAULT_PAGE_SIZE,
    ) -> ExtractionRunPage:
        await self._require_project_owner(project_id, user_id)
        page, page_size = self._validate_pagination(page, page_size)
        status_value = self._normalize_status(status)
        runs, total = await self.db_ops.list_extraction_runs(
            project_id,
            chapter_id=chapter_id,
            status=status_value,
            page=page,
            page_size=page_size,
        )
        return ExtractionRunPage(runs=runs, total=total, page=page, page_size=page_size)

    async def get_run(self, project_id: str, run_id: str, user_id: str) -> NovelKnowledgeExtractionRun:
        await self._require_project_owner(project_id, user_id)
        run = await self.db_ops.get_extraction_run(run_id, project_id)
        if run is None:
            raise NovelExtractionRunNotFoundException(run_id)
        return run

    # ------------------------------------------------------------------ #
    # Worker path
    # ------------------------------------------------------------------ #
    async def execute_run(self, run_id: str) -> Dict[str, Any]:
        """Claim and execute one run (Celery task body).

        Phases: claim (own transaction) -> read-only preparation -> model calls
        with no transaction open (lease renewed by a heartbeat while they run)
        -> plan validation -> one fenced transaction that writes the knowledge
        plan and the ``SUCCEEDED`` state. Failures are recorded on the run; an
        unexpected database error propagates (the run stays ``RUNNING`` until
        its lease expires and Beat reclaims it).
        """
        run = await self.db_ops.get_extraction_run(run_id)
        if run is None:
            return {"run_id": run_id, "status": "missing"}
        if run.status == ExtractionRunStatus.SUCCEEDED:
            return {
                "run_id": run_id,
                "status": EXTRACTION_STATUS_COMPLETED,
                "skipped": "already_succeeded",
                "result_counts": run.result_counts,
            }
        if run.status == ExtractionRunStatus.CANCELLED:
            return {"run_id": run_id, "status": "cancelled", "skipped": "cancelled"}

        claimed = await self.db_ops.claim_extraction_run(run_id, lease_seconds=self.lease_seconds)
        await self._commit()
        if claimed is None:
            # Duplicate delivery, exhausted attempts, or already running.
            return {"run_id": run_id, "status": "not_claimed"}

        run_pk = claimed.id
        project_id = claimed.project_id
        chapter_id = claimed.chapter_id
        revision_id = claimed.revision_id
        user_id = claimed.created_by
        prompt_version = claimed.prompt_version
        lease = claimed.lease_owner

        service = NovelKnowledgeExtractionService(
            session=self._session, content_store=self.content_store, completion_service=self.completion_service
        )
        try:
            preparation = await service.prepare_extraction(
                project_id, chapter_id, revision_id, user_id, prompt_version=prompt_version
            )
        except Exception as exc:  # noqa: BLE001 - recorded on the run, never raised
            logger.warning("knowledge extraction run %s could not be prepared: %s", run_id, exc)
            await self._rollback()
            await self.db_ops.fail_extraction_run(
                run_pk, lease, error_code=EXTRACTION_ERROR_PREPARE, error_message=str(exc)
            )
            await self._commit()
            return {
                "run_id": run_id,
                "status": "failed",
                "error_code": EXTRACTION_ERROR_PREPARE,
                "error": str(exc),
            }

        # Close the read transaction before the model calls.
        await self._commit()

        if preparation.status == EXTRACTION_PREPARATION_EMPTY:
            finalized = await self.db_ops.finalize_extraction_run_atomic(
                run_pk,
                lease,
                result_counts={"status": EXTRACTION_STATUS_EMPTY},
                model_snapshot=preparation.model_snapshot,
                provider_snapshot=preparation.provider_snapshot,
            )
            await self._commit()
            return self._finalize_payload(run_id, finalized, empty=True)

        # Long model calls must not outlive the lease: refresh it in the
        # background and refuse to persist if the lease is lost meanwhile.
        generated, lease_lost = await self._generate_with_heartbeat(run_pk, lease, preparation)
        if lease_lost:
            return {"run_id": run_id, "status": "lease_lost"}
        if generated.failed:
            await self.db_ops.fail_extraction_run(
                run_pk,
                lease,
                error_code=generated.error_code,
                error_message=generated.error,
                model_snapshot=preparation.model_snapshot,
                provider_snapshot=preparation.provider_snapshot,
            )
            await self._commit()
            payload = {
                "run_id": run_id,
                "status": "failed",
                "error_code": generated.error_code,
                "error": generated.error,
            }
            if generated.segment_index is not None:
                payload["segment_index"] = generated.segment_index
            return payload

        plan = generated.plan
        try:
            await service.verify_plan_for_persist(plan, preparation.content, project_id)
        except ExtractionValidationError as exc:
            logger.warning("knowledge extraction plan for run %s is not persistable: %s", run_id, exc)
            await self.db_ops.fail_extraction_run(
                run_pk,
                lease,
                error_code=EXTRACTION_ERROR_INVALID_OUTPUT,
                error_message=str(exc),
                model_snapshot=preparation.model_snapshot,
                provider_snapshot=preparation.provider_snapshot,
            )
            await self._commit()
            return {
                "run_id": run_id,
                "status": "failed",
                "error_code": EXTRACTION_ERROR_INVALID_OUTPUT,
                "error": str(exc),
            }

        # Make sure the lease is still ours right before the finalize fence.
        if not await self._renew_lease(run_pk, lease):
            return {"run_id": run_id, "status": "lease_lost"}

        result_counts: Dict[str, object] = {
            "status": EXTRACTION_STATUS_COMPLETED,
            "prompt": {"requested": prompt_version, "template": generated.template},
            "segmentation": generated.segmentation,
            "context": {
                "mode": "confirmed",
                "entities": generated.context_entities,
                "relationships": generated.context_relationships,
                "truncated": generated.context_truncated,
            },
        }

        async def _persist(session: AsyncSession) -> Dict[str, object]:
            persist_service = NovelKnowledgeExtractionService(
                session=session,
                content_store=self.content_store,
                completion_service=self.completion_service,
            )
            stats = await persist_service.persist_extraction_plan(
                project_id=project_id,
                chapter_id=chapter_id,
                revision_id=revision_id,
                user_id=user_id,
                run_id=run_pk,
                plan=plan,
                chapter_content=preparation.content,
            )
            return {**result_counts, **stats}

        finalized = await self.db_ops.finalize_extraction_run_atomic(
            run_pk,
            lease,
            _persist,
            model_snapshot=preparation.model_snapshot,
            provider_snapshot=preparation.provider_snapshot,
        )
        await self._commit()
        return self._finalize_payload(run_id, finalized)

    async def recover_stale_runs(self, *, limit: int = DEFAULT_RECOVERY_BATCH, now=None) -> Dict[str, int]:
        """Beat pass: reclaim expired leases and re-dispatch a bounded set.

        Only runs that are genuinely claimable are published: expired
        ``RUNNING`` rows reclaimed back to ``PENDING`` and ``PENDING`` rows that
        stayed unclaimed past the dispatch grace period. ``RUNNING`` rows with a
        live lease are never touched, so the scan cannot flood the queue.
        """
        now = now or utc_now()
        reclaimed = await self.db_ops.reclaim_expired_extraction_runs(now=now, limit=limit)
        budget = max(0, limit - len(reclaimed))
        stale_pending = []
        if budget:
            stale_pending = await self.db_ops.list_stale_pending_extraction_runs(
                created_before=now - STALE_PENDING_GRACE, limit=budget
            )

        dispatched = 0
        for run in reclaimed:
            if run.status == ExtractionRunStatus.PENDING:
                _dispatch_extraction_run(run.id)
                dispatched += 1
        for run in stale_pending:
            _dispatch_extraction_run(run.id)
            dispatched += 1

        return {
            "reclaimed": len(reclaimed),
            "redispatched": dispatched,
            "stale_pending": len(stale_pending),
        }

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    async def _generate_with_heartbeat(self, run_id: str, lease: str, preparation):
        """Run the model calls while refreshing the lease in the background.

        Returns ``(plan_result, lease_lost)``. The heartbeat can only renew with
        the current fencing token and an unexpired lease, so Beat never reclaims
        a run that is actively extracting, and a stale worker notices the loss
        before it tries to persist anything.
        """
        stop = asyncio.Event()
        lost: List[bool] = []
        heartbeat = asyncio.create_task(self._lease_heartbeat(run_id, lease, stop, lost))
        try:
            service = NovelKnowledgeExtractionService(
                session=self._session,
                content_store=self.content_store,
                completion_service=self.completion_service,
            )
            generated = await service.generate_plan(preparation)
        finally:
            stop.set()
            with contextlib.suppress(Exception):
                await heartbeat
        if lost:
            logger.warning("knowledge extraction run %s lost its lease during the model call", run_id)
            return None, True
        return generated, False

    async def _lease_heartbeat(self, run_id: str, lease: str, stop: asyncio.Event, lost: List[bool]) -> None:
        interval = max(0.05, float(self.lease_heartbeat_seconds))
        while True:
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                return
            except asyncio.TimeoutError:
                pass
            try:
                renewed = await self._renew_lease(run_id, lease)
            except Exception as exc:  # noqa: BLE001 - the worker must stop, not crash the loop
                logger.warning("could not renew the lease of extraction run %s: %s", run_id, exc)
                await self._rollback()
                lost.append(True)
                return
            if not renewed:
                lost.append(True)
                return

    async def _renew_lease(self, run_id: str, lease: str) -> bool:
        renewed = await self.db_ops.renew_extraction_run_lease(run_id, lease, lease_seconds=self.lease_seconds)
        await self._commit()
        return renewed is not None

    async def _reuse_or_requeue(self, existing: NovelKnowledgeExtractionRun, project_id: str) -> ExtractionRunRequest:
        if existing.status in (ExtractionRunStatus.FAILED, ExtractionRunStatus.CANCELLED):
            requeued = await self.db_ops.requeue_extraction_run(existing.id, project_id)
            if requeued is not None:
                _dispatch_extraction_run(requeued.id)
                return ExtractionRunRequest(requeued, created=False)
            refreshed = await self.db_ops.get_extraction_run(existing.id, project_id)
            return ExtractionRunRequest(refreshed or existing, created=False)
        return ExtractionRunRequest(existing, created=False)

    @staticmethod
    def _run_in_progress(chapter_id: str, revision_id: str, active_run_id: Optional[str]):
        return NovelInvalidOperationException(
            "another extraction run is in progress for this revision",
            {
                "chapter_id": chapter_id,
                "revision_id": revision_id,
                "active_run_id": active_run_id,
                "reason": "run_in_progress",
            },
        )

    async def _require_project_owner(self, project_id: str, user_id: str) -> None:
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

    @staticmethod
    def _normalize_limit(limit: Optional[int]) -> int:
        if limit is None:
            return DEFAULT_BATCH_LIMIT
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValidationException("limit must be a positive integer", {"limit": limit})
        if limit > MAX_BATCH_CHAPTERS:
            raise ValidationException("limit exceeds the maximum", {"limit": limit, "max": MAX_BATCH_CHAPTERS})
        return limit

    @staticmethod
    def _validate_pagination(page: int, page_size: int):
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValidationException("page must be a positive integer", {"page": page})
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise ValidationException("page_size must be a positive integer", {"page_size": page_size})
        if page_size > RUNS_MAX_PAGE_SIZE:
            raise ValidationException(
                "page_size exceeds the maximum", {"page_size": page_size, "max": RUNS_MAX_PAGE_SIZE}
            )
        return page, page_size

    @staticmethod
    def _normalize_status(status: Optional[str]):
        if status is None or isinstance(status, ExtractionRunStatus):
            return status
        if not isinstance(status, str):
            raise ValidationException("invalid run status", {"status": status})
        try:
            return ExtractionRunStatus(status.strip().upper())
        except ValueError as exc:
            raise ValidationException("invalid run status", {"status": status}) from exc

    @staticmethod
    def _finalize_payload(run_id: str, finalized, empty: bool = False) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "run_id": run_id,
            "status": EXTRACTION_STATUS_EMPTY if empty else EXTRACTION_STATUS_COMPLETED,
            "counts": finalized.counts,
        }
        if finalized.status != EXTRACTION_RUN_FINALIZE_SUCCEEDED:
            payload["status"] = "lease_lost"
            if finalized.status == EXTRACTION_RUN_FINALIZE_LEASE_LOST:
                logger.warning("extraction run %s lost its lease before finalizing", run_id)
        return payload

    async def _commit(self) -> None:
        if self._session is not None:
            await self._session.commit()

    async def _rollback(self) -> None:
        if self._session is not None:
            await self._session.rollback()


async def run_extraction_run_task_body(
    session: AsyncSession,
    run_id: str,
    *,
    content_store=None,
    completion_service=None,
) -> Dict[str, Any]:
    """Celery task body: execute one persisted run, never leaking a bad session."""
    service = NovelKnowledgeExtractionRunService(
        session=session, content_store=content_store, completion_service=completion_service
    )
    try:
        return await service.execute_run(run_id)
    except Exception:
        await session.rollback()
        raise


novel_knowledge_extraction_run_service = NovelKnowledgeExtractionRunService()
