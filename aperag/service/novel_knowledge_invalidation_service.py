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

"""Business service for novel knowledge invalidation (M2.3.5).

Sits on top of the M2.3.1 repository layer through :class:`AsyncDatabaseOps`; it
never opens its own session, never runs ad-hoc SQL and never mutates ORM rows
directly. The whole write of one job (lease fencing + evidence downgrade +
knowledge recompute + job completion) happens inside the single transaction of
:meth:`AsyncNovelKnowledgeInvalidationJobRepositoryMixin.apply_invalidation_atomic`.

Responsibilities of this layer:

- project-permission checks for every user-facing operation;
- job creation (idempotent, same chapter + target revision ⇒ one active job);
- scheduling: claim (atomic CAS), lease renewal, completion, failure, retry
  back-off, expired-lease recovery;
- the invalidation scope of a body change, computed from the real
  ``ChapterRevision.base_revision_id`` chain (§10.1) — never from
  ``revision_number`` ordering;
- the explicit, idempotent manual retry of a ``FAILED`` job.

Status vocabulary is the model's own (``PENDING`` / ``RUNNING`` / ``DONE`` /
``FAILED``); this milestone adds no status, column or migration. There is no
``CANCELLED`` state in the current model, so cancelling is not implemented.

M2.7.5a wires the service into the body-saving path and makes the scope
incremental:

- a new ``ChapterRevision`` enqueues its job **in the same transaction**
  (``create_chapter_revision_atomic``); ``ChapterRevisionService`` dispatches it
  only after that commit, and Beat re-publishes any job whose dispatch was lost;
- the worker computes the revision diff outside the write transaction and marks
  **only** the ``VALID`` evidence whose span the change touched as ``STALE``,
  keeping evidence on unchanged text valid (``strategy='DIFF'``). When no
  reliable mapping is possible (missing body object, broken diff, massive
  rewrite) it falls back to invalidating the whole superseded body
  (``strategy='CHAPTER'``, the pre-M2.7.5a behaviour) and records that choice;
- ``STALE`` keeps its meaning "anchored on a body version that this save
  replaced"; ``INVALIDATED`` (an explicit human/system judgement) is never
  written here. Evidence, revisions, review logs and merge logs are append-only:
  nothing is deleted, re-confirmed or auto-merged, and a preserved evidence row
  keeps its original ``revision_id`` (the revision it was extracted from).
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelInvalidationJobNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelRevisionNotFoundException,
    ValidationException,
)
from aperag.novel.diff import compute_diff, compute_unchanged_spans, is_large_rewrite, sha256_hex
from aperag.novel.knowledge_models import (
    InvalidationJobStatus,
    InvalidationStrategy,
    NovelKnowledgeInvalidationJob,
)
from aperag.novel.knowledge_resolution import RevisionChainError, resolve_superseded_revision_ids
from aperag.novel.repositories import (
    INVALIDATION_APPLY_DONE,
    INVALIDATION_APPLY_LEASE_LOST,
    INVALIDATION_APPLY_NOT_FOUND,
)
from aperag.utils.utils import utc_now

logger = logging.getLogger(__name__)

#: Outcomes of :meth:`NovelKnowledgeInvalidationService.execute_job`.
INVALIDATION_EXECUTION_DONE = "done"
INVALIDATION_EXECUTION_LEASE_LOST = "lease_lost"
INVALIDATION_EXECUTION_NOT_FOUND = "not_found"
INVALIDATION_EXECUTION_FAILED = "failed"  # transient error, another attempt scheduled
INVALIDATION_EXECUTION_FAILED_PERMANENTLY = "failed_permanently"  # no automatic retry

#: Maximum number of jobs one Beat recovery pass touches / one worker task runs.
DEFAULT_RECOVERY_BATCH = 20
DEFAULT_WORKER_BATCH = 5

#: A ``PENDING`` job older than this was never picked up (lost dispatch) and is
#: re-published by Beat. Comfortably above the post-commit dispatch latency.
STALE_PENDING_GRACE = timedelta(minutes=10)

JOBS_DEFAULT_PAGE_SIZE = 20
JOBS_MAX_PAGE_SIZE = 100


@dataclass
class InvalidationPlan:
    """How one job should be applied, computed **outside** the write transaction.

    ``strategy`` is ``NONE`` (nothing was replaced), ``DIFF`` (precise scope from
    the revision diff) or ``CHAPTER`` (safe fallback). ``preserve_evidence_ids``
    are the ``VALID`` evidence rows whose quoted body text the diff proved
    unchanged; ``fallback_reason`` explains a ``CHAPTER`` decision in the worker
    log. Nothing here is trusted blindly: the IDs are re-checked against the
    ``VALID`` scope inside the fenced transaction.
    """

    strategy: str
    preserve_evidence_ids: List[str] = field(default_factory=list)
    superseded_revision_ids: List[str] = field(default_factory=list)
    fallback_reason: Optional[str] = None


@dataclass
class InvalidationJobPage:
    jobs: List[NovelKnowledgeInvalidationJob]
    total: int
    page: int
    page_size: int


def _evidence_maps_to_unchanged_span(evidence, old_text: str, spans: List[tuple]) -> bool:
    """``True`` when an evidence row still quotes an unchanged part of the body.

    The row is preserved only when **all** of the following hold:

    - it has a real span (``[span_start, span_end)``, ``span_unit='char'``);
    - the span is inside the old body and inside one span the diff proved
      unchanged (so the same characters exist at a mapped position in the new
      body);
    - the text at that span equals ``quote`` (or its ``quote_hash``), which
      *verifies* the span rather than searching for the quote: identical text
      elsewhere in the chapter can never make a stale span look valid.

    Anything else (no span, changed/deleted region, mismatching quote) is left to
    the normal invalidation, i.e. it becomes ``STALE``.
    """
    start = getattr(evidence, "span_start", None)
    end = getattr(evidence, "span_end", None)
    if start is None or end is None or end <= start or start < 0:
        return False
    if end > len(old_text):
        return False
    if not any(span_start <= start and end <= span_end for span_start, span_end in spans):
        return False

    quoted = old_text[start:end]
    if evidence.quote is not None:
        return quoted == evidence.quote
    if evidence.quote_hash:
        return sha256_hex(quoted) == evidence.quote_hash
    return False


@dataclass
class InvalidationExecution:
    """Result of executing one claimed job.

    ``status`` is one of the ``INVALIDATION_EXECUTION_*`` constants. Counters are
    only meaningful for ``done``; every other outcome wrote nothing (``failed`` /
    ``failed_permanently`` rolled the knowledge changes back with the lease).
    """

    job_id: str
    status: str
    error: Optional[str] = None
    job: Optional[NovelKnowledgeInvalidationJob] = None
    superseded_revision_ids: List[str] = field(default_factory=list)
    evidence_marked_stale: int = 0
    evidence_preserved: int = 0
    strategy: Optional[str] = None
    entities_recomputed: int = 0
    entities_flagged_current: int = 0
    entities_cleared: int = 0
    aliases_in_scope: int = 0
    relationships_in_scope: int = 0


class NovelKnowledgeInvalidationService:
    """Persistent, leased and fenced knowledge-invalidation scheduling."""

    #: Lease granted on claim; must comfortably exceed one invalidation run.
    DEFAULT_LEASE_SECONDS = 300
    #: Back-off before a failed job becomes claimable again.
    DEFAULT_RETRY_DELAY_SECONDS = 60

    def __init__(self, session: Optional[AsyncSession] = None, *, content_store=None):
        self._session = session
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)
        # The body object store is only needed to compute the revision diff. It is
        # optional so the scheduling/API paths (and the existing tests) do not
        # depend on it: without it the worker safely falls back to chapter scope.
        self.content_store = content_store

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    async def _ensure_project_owner(self, project_id: str, user_id: str) -> None:
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

    async def _require_job(self, job_id: str, user_id: str) -> NovelKnowledgeInvalidationJob:
        """Load a job of a project owned by ``user_id`` (cross-project reads look missing)."""
        job = await self.db_ops.get_invalidation_job(job_id)
        if job is None:
            raise NovelInvalidationJobNotFoundException(job_id)
        await self._ensure_project_owner(str(job.project_id), user_id)
        return job

    @staticmethod
    def _validate_lease_seconds(lease_seconds: int) -> int:
        if not isinstance(lease_seconds, int) or lease_seconds <= 0:
            raise ValidationException("lease_seconds must be a positive integer", {"lease_seconds": lease_seconds})
        return lease_seconds

    def _lease_seconds(self, lease_seconds: Optional[int]) -> int:
        return self._validate_lease_seconds(self.DEFAULT_LEASE_SECONDS if lease_seconds is None else lease_seconds)

    # ------------------------------------------------------------------ #
    # Job creation / queries (user facing)
    # ------------------------------------------------------------------ #
    async def enqueue_invalidation(
        self,
        project_id: str,
        user_id: str,
        *,
        chapter_id: str,
        target_revision_id: str,
        base_revision_id: Optional[str] = None,
    ) -> NovelKnowledgeInvalidationJob:
        """Enqueue (or return the already active) invalidation job of one body change.

        ``base_revision_id`` must be the *direct* base of ``target_revision_id``
        (``ChapterRevision.base_revision_id``), and both must be ``None`` for a
        chapter's first save: the invalidation scope is ``{base} ∪ ancestors(base)``,
        so any other pairing would invalidate the wrong versions. Repeating the
        same ``(chapter_id, target_revision_id)`` returns the existing active job
        instead of inserting a duplicate.
        """
        await self._ensure_project_owner(project_id, user_id)
        chapter = await self.db_ops.get_novel_chapter(chapter_id, project_id)
        if chapter is None:
            raise NovelChapterNotFoundException(chapter_id)

        target_revision = await self.db_ops.get_chapter_revision(target_revision_id)
        if target_revision is None or target_revision.chapter_id != chapter_id:
            raise NovelRevisionNotFoundException(target_revision_id)
        if base_revision_id is not None:
            base_revision = await self.db_ops.get_chapter_revision(base_revision_id)
            if base_revision is None or base_revision.chapter_id != chapter_id:
                raise NovelInvalidOperationException(
                    "base_revision_id must be a revision of the same chapter",
                    {"chapter_id": chapter_id, "base_revision_id": base_revision_id},
                )
            if base_revision_id == target_revision_id:
                raise NovelInvalidOperationException(
                    "base_revision_id must differ from target_revision_id",
                    {"chapter_id": chapter_id, "target_revision_id": target_revision_id},
                )

        # The scope is derived from the real revision chain, so the caller's base
        # must be the target's own direct base — never an arbitrary older revision
        # of the same chapter and never a base on a first save.
        expected_base_revision_id = target_revision.base_revision_id
        if base_revision_id != expected_base_revision_id:
            raise NovelInvalidOperationException(
                "base_revision_id must be the direct base revision of target_revision_id",
                {
                    "chapter_id": chapter_id,
                    "target_revision_id": target_revision_id,
                    "base_revision_id": base_revision_id,
                    "expected_base_revision_id": expected_base_revision_id,
                },
            )

        return await self.db_ops.enqueue_invalidation_job_atomic(
            project_id, chapter_id, target_revision_id, base_revision_id
        )

    async def get_job(self, job_id: str, user_id: str) -> NovelKnowledgeInvalidationJob:
        return await self._require_job(job_id, user_id)

    async def list_jobs(
        self,
        project_id: str,
        user_id: str,
        *,
        status: Optional[InvalidationJobStatus] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[NovelKnowledgeInvalidationJob]:
        """List a project's invalidation jobs (newest first), optionally by status."""
        await self._ensure_project_owner(project_id, user_id)
        if status is not None and not isinstance(status, InvalidationJobStatus):
            raise ValidationException("invalid status", {"status": str(status)})
        return await self.db_ops.list_invalidation_jobs_by_project(
            project_id, status=status, limit=limit, offset=offset
        )

    async def compute_invalidation_scope(
        self,
        project_id: str,
        user_id: str,
        *,
        chapter_id: str,
        base_revision_id: Optional[str],
    ) -> List[str]:
        """Return the revisions a new body revision replaced, closest ancestor first.

        Read-only counterpart of the scope computed inside
        :meth:`execute_job`: ``{base_revision_id} ∪ ancestors(base_revision_id)``
        walked along ``base_revision_id``. A broken chain raises instead of
        falling back to ``revision_number`` ordering.
        """
        await self._ensure_project_owner(project_id, user_id)
        chapter = await self.db_ops.get_novel_chapter(chapter_id, project_id)
        if chapter is None:
            raise NovelChapterNotFoundException(chapter_id)

        revisions = await self.db_ops.list_chapter_revisions_for_chain(chapter_id)
        try:
            return resolve_superseded_revision_ids(revisions, base_revision_id, chapter_id=chapter_id)
        except RevisionChainError as exc:
            raise NovelInvalidOperationException(
                "the chapter revision chain cannot be resolved",
                {"chapter_id": chapter_id, "base_revision_id": base_revision_id, "reason": str(exc)},
            ) from exc

    # ------------------------------------------------------------------ #
    # Scheduling (worker facing)
    # ------------------------------------------------------------------ #
    async def claim_job(
        self,
        job_id: str,
        *,
        lease_seconds: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> Optional[NovelKnowledgeInvalidationJob]:
        """Atomically lease one job; ``None`` means someone else owns it (or it is not due)."""
        lease_seconds = self._lease_seconds(lease_seconds)
        return await self.db_ops.claim_invalidation_job(job_id, lease_seconds=lease_seconds, now=now)

    async def claim_next_job(
        self,
        *,
        lease_seconds: Optional[int] = None,
        now: Optional[datetime] = None,
        limit: int = 100,
    ) -> Optional[NovelKnowledgeInvalidationJob]:
        """Lease the first claimable job; losers of a race simply try the next one."""
        lease_seconds = self._lease_seconds(lease_seconds)
        now = now or utc_now()
        candidates = await self.db_ops.list_retryable_invalidation_jobs(now=now, limit=limit)
        for candidate in candidates:
            claimed = await self.db_ops.claim_invalidation_job(str(candidate.id), lease_seconds=lease_seconds, now=now)
            if claimed is not None:
                return claimed
        return None

    async def renew_lease(
        self,
        job_id: str,
        lease_token: str,
        *,
        lease_seconds: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> bool:
        """Heartbeat a lease. ``False`` means the token is stale or the lease expired."""
        lease_seconds = self._lease_seconds(lease_seconds)
        if not lease_token:
            raise ValidationException("lease_token is required")
        return await self.db_ops.renew_invalidation_job_lease(job_id, lease_token, lease_seconds=lease_seconds, now=now)

    async def execute_job(
        self,
        job_id: str,
        lease_token: str,
        *,
        now: Optional[datetime] = None,
        retry_delay_seconds: Optional[int] = None,
    ) -> InvalidationExecution:
        """Apply the invalidation of an already claimed job and settle its state.

        The knowledge changes and the ``DONE`` transition share one transaction,
        so a failure (or a lost lease) leaves no partial result behind: a
        transient error re-queues the job with back-off, an unrecoverable error
        (broken revision chain) pins it to ``FAILED`` without further automatic
        retries, and a lost lease is reported without touching anything.
        """
        if not lease_token:
            raise ValidationException("lease_token is required")
        now = now or utc_now()
        retry_delay_seconds = self.DEFAULT_RETRY_DELAY_SECONDS if retry_delay_seconds is None else retry_delay_seconds

        # The diff is computed *outside* the write transaction (it only reads the
        # two body objects); the fenced transaction then applies the resulting
        # scope and the DONE state atomically. Planning a broken revision chain is
        # an unrecoverable error and is settled like one below.
        try:
            plan = await self._plan_invalidation(job_id)
            if plan.fallback_reason:
                logger.info("invalidation job %s falls back to chapter scope: %s", job_id, plan.fallback_reason)
            result = await self.db_ops.apply_invalidation_atomic(
                job_id,
                lease_token,
                now=now,
                preserve_evidence_ids=plan.preserve_evidence_ids,
                strategy=plan.strategy,
            )
        except RevisionChainError as exc:
            logger.warning("invalidation job %s cannot determine its scope: %s", job_id, exc)
            await self.db_ops.fail_invalidation_job_permanently(job_id, lease_token, str(exc), now=now)
            return InvalidationExecution(job_id, INVALIDATION_EXECUTION_FAILED_PERMANENTLY, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - the job row records the failure
            logger.exception("invalidation job %s failed; retry scheduled", job_id)
            await self.db_ops.fail_invalidation_job(
                job_id,
                lease_token,
                str(exc),
                next_retry_at=now + timedelta(seconds=retry_delay_seconds),
                now=now,
            )
            return InvalidationExecution(job_id, INVALIDATION_EXECUTION_FAILED, error=str(exc))

        if result.status == INVALIDATION_APPLY_NOT_FOUND:
            return InvalidationExecution(job_id, INVALIDATION_EXECUTION_NOT_FOUND)
        if result.status == INVALIDATION_APPLY_LEASE_LOST:
            logger.info("invalidation job %s lost its lease before writing; discarded", job_id)
            return InvalidationExecution(job_id, INVALIDATION_EXECUTION_LEASE_LOST)
        if result.status != INVALIDATION_APPLY_DONE:  # pragma: no cover - defensive
            raise RuntimeError(f"unexpected invalidation apply status: {result.status}")

        logger.info(
            "invalidation job %s done (strategy=%s, evidence=%s, preserved=%s, entities=%s, cleared=%s)",
            job_id,
            result.strategy,
            result.evidence_marked_stale,
            result.evidence_preserved,
            result.entities_recomputed,
            result.entities_cleared,
        )
        return InvalidationExecution(
            job_id,
            INVALIDATION_EXECUTION_DONE,
            job=result.job,
            superseded_revision_ids=list(result.superseded_revision_ids),
            evidence_marked_stale=result.evidence_marked_stale,
            evidence_preserved=result.evidence_preserved,
            strategy=result.strategy,
            entities_recomputed=result.entities_recomputed,
            entities_flagged_current=result.entities_flagged_current,
            entities_cleared=result.entities_cleared,
            aliases_in_scope=result.aliases_in_scope,
            relationships_in_scope=result.relationships_in_scope,
        )

    async def _plan_invalidation(self, job_id: str) -> InvalidationPlan:
        """Decide the invalidation scope of one job before the write transaction.

        The only expensive inputs (the two body objects) are read here, so the
        fenced transaction stays short. Every failure — job vanished, missing body
        object, broken diff, or a rewrite too large to map span by span — returns
        the safe ``CHAPTER`` fallback, which is exactly the pre-M2.7.5a behaviour
        (every ``VALID`` evidence of the superseded revisions goes ``STALE``).
        """

        def fallback(reason: str, superseded: Optional[List[str]] = None) -> InvalidationPlan:
            return InvalidationPlan(
                strategy=InvalidationStrategy.CHAPTER.value,
                superseded_revision_ids=list(superseded or []),
                fallback_reason=reason,
            )

        job = await self.db_ops.get_invalidation_job(job_id)
        if job is None:
            return fallback("job_missing")
        if job.base_revision_id is None:
            # First save: nothing was replaced, so nothing may be invalidated.
            return InvalidationPlan(strategy=InvalidationStrategy.NONE.value)
        if self.content_store is None:
            return fallback("content_store_unavailable")

        try:
            revisions = await self.db_ops.list_chapter_revisions_for_chain(job.chapter_id)
            superseded = resolve_superseded_revision_ids(revisions, job.base_revision_id, chapter_id=job.chapter_id)
            base_revision = await self.db_ops.get_chapter_revision(job.base_revision_id)
            target_revision = await self.db_ops.get_chapter_revision(job.target_revision_id)
            if base_revision is None or target_revision is None:
                return fallback("revision_missing", superseded)

            old_text = await self.content_store.load_content(base_revision.content_path)
            new_text = await self.content_store.load_content(target_revision.content_path)
            if old_text is None or new_text is None:
                return fallback("body_unavailable", superseded)

            diff = compute_diff(old_text, new_text)
            if not diff.changed:  # pragma: no cover - identical bodies are not versioned
                return fallback("identical_body", superseded)
            if is_large_rewrite(diff, new_text):
                return fallback("large_rewrite", superseded)

            spans = compute_unchanged_spans(old_text, new_text)
            candidates = await self.db_ops.list_valid_evidence_for_revisions(job.project_id, job.chapter_id, superseded)
            preserved = [
                evidence.id for evidence in candidates if _evidence_maps_to_unchanged_span(evidence, old_text, spans)
            ]
            return InvalidationPlan(
                strategy=InvalidationStrategy.DIFF.value,
                preserve_evidence_ids=preserved,
                superseded_revision_ids=list(superseded),
            )
        except RevisionChainError:
            # The transaction must fail this job permanently, not fall back: an
            # unresolvable chain makes *any* scope guess unsafe.
            raise
        except Exception as exc:  # noqa: BLE001 - any planning error must be safe
            logger.warning("could not plan the invalidation scope of job %s: %s", job_id, exc)
            return fallback("plan_failed")

    async def run_next_job(
        self,
        *,
        lease_seconds: Optional[int] = None,
        now: Optional[datetime] = None,
        limit: int = 100,
        retry_delay_seconds: Optional[int] = None,
    ) -> Optional[InvalidationExecution]:
        """Claim and execute one job; ``None`` when nothing is claimable."""
        claimed = await self.claim_next_job(lease_seconds=lease_seconds, now=now, limit=limit)
        if claimed is None:
            return None
        return await self.execute_job(
            str(claimed.id),
            str(claimed.lease_token),
            now=now,
            retry_delay_seconds=retry_delay_seconds,
        )

    async def recover_expired_jobs(
        self, *, now: Optional[datetime] = None, limit: int = 100
    ) -> List[NovelKnowledgeInvalidationJob]:
        """Return lease-expired ``RUNNING`` jobs to ``PENDING`` (or ``FAILED`` if exhausted)."""
        reclaimed = await self.db_ops.reclaim_expired_invalidation_jobs(now=now, limit=limit)
        if reclaimed:
            logger.info("recovered %s expired invalidation job(s)", len(reclaimed))
        return reclaimed

    async def recover_stale_jobs(self, *, limit: int = DEFAULT_RECOVERY_BATCH, now: Optional[datetime] = None) -> dict:
        """Beat pass: reclaim expired leases and re-dispatch a bounded set.

        Responsibilities stay disjoint from the extraction-run recovery: this
        pass only touches ``novel_knowledge_invalidation_job``. It never
        re-publishes a ``RUNNING`` job that still owns a live lease and never
        touches ``DONE`` rows, so duplicate processing is impossible and one
        scan cannot flood the queue.
        """
        now = now or utc_now()
        reclaimed = await self.recover_expired_jobs(now=now, limit=limit)
        budget = max(0, limit - len(reclaimed))
        stale_pending = []
        if budget:
            stale_pending = await self.db_ops.list_stale_pending_invalidation_jobs(
                created_before=now - STALE_PENDING_GRACE, limit=budget
            )

        dispatched = 0
        for job in reclaimed:
            if job.status == InvalidationJobStatus.PENDING:
                dispatch_invalidation_job(str(job.id))
                dispatched += 1
        for job in stale_pending:
            dispatch_invalidation_job(str(job.id))
            dispatched += 1

        return {
            "reclaimed": len(reclaimed),
            "redispatched": dispatched,
            "stale_pending": len(stale_pending),
        }

    # ------------------------------------------------------------------ #
    # Explicit manual retry / incremental extraction (user facing)
    # ------------------------------------------------------------------ #
    async def retry_failed_job(
        self, job_id: str, user_id: str, *, now: Optional[datetime] = None
    ) -> NovelKnowledgeInvalidationJob:
        """Requeue a ``FAILED`` job for exactly one more run.

        Only ``FAILED`` may be reset: ``PENDING`` / ``RUNNING`` / ``DONE`` are
        rejected, so a retry can never re-run a completed invalidation, steal a
        live lease or duplicate a queued job. No new job row is created; the
        previous ``last_error`` is kept as the failure record until the retried
        execution succeeds.
        """
        job = await self._require_job(job_id, user_id)
        if job.status != InvalidationJobStatus.FAILED:
            raise NovelInvalidOperationException(
                "only a FAILED invalidation job can be retried",
                {"job_id": job_id, "status": getattr(job.status, "value", job.status)},
            )

        retried = await self.db_ops.retry_invalidation_job_atomic(job_id, str(job.project_id), now=now)
        if retried is None:
            raise NovelInvalidOperationException(
                "the invalidation job is no longer in FAILED state; reload and retry",
                {"job_id": job_id},
            )
        # The requeue is committed; only now may a worker be told to pick it up.
        dispatch_invalidation_job(str(retried.id))
        logger.info("invalidation job %s manually requeued by %s", job_id, user_id)
        return retried

    async def trigger_incremental_extraction(
        self,
        project_id: str,
        job_id: str,
        user_id: str,
        *,
        prompt_version: Optional[str] = None,
    ):
        """Queue the incremental extraction that follows a finished invalidation.

        Scope decision (no guessing, no partial re-extraction): the *affected
        chapter* is re-extracted from the job's ``target_revision_id`` — the new
        body the save created — because surrounding context, references and
        relationships may have changed outside the edited lines. Everything else
        is reused from M2.7.2/M2.7.3:

        - the run is created by :class:`NovelKnowledgeExtractionRunService`, so it
          is idempotent per ``(chapter, revision, prompt, config)`` and a
          ``SUCCEEDED`` run is never sent to the model twice;
        - the extracted knowledge stays **candidate** knowledge (the review state
          machine is untouched) and the new evidence is anchored on the new
          revision;
        - old evidence / revisions / review logs are never touched, so history
          stays traceable.

        Only a ``DONE`` job may trigger it: an invalidation that is still running
        (or failed) has not settled which old evidence is stale yet.
        """
        job = await self._require_job(job_id, user_id)
        if str(job.project_id) != project_id:
            raise NovelInvalidationJobNotFoundException(job_id)
        if job.status != InvalidationJobStatus.DONE:
            raise NovelInvalidOperationException(
                "incremental extraction requires a DONE invalidation job",
                {"job_id": job_id, "status": getattr(job.status, "value", job.status)},
            )

        # Imported lazily: the extraction-run service pulls in the model stack.
        from aperag.service.novel_knowledge_extraction_run_service import (
            NovelKnowledgeExtractionRunService,
        )

        extraction_service = NovelKnowledgeExtractionRunService(session=self._session, content_store=self.content_store)
        return await extraction_service.request_chapter_extraction(
            project_id,
            str(job.chapter_id),
            user_id,
            revision_id=str(job.target_revision_id),
            prompt_version=prompt_version,
        )

    # ------------------------------------------------------------------ #
    # Job listing (user facing)
    # ------------------------------------------------------------------ #
    async def list_jobs_page(
        self,
        project_id: str,
        user_id: str,
        *,
        status: Optional[str] = None,
        chapter_id: Optional[str] = None,
        page: int = 1,
        page_size: int = JOBS_DEFAULT_PAGE_SIZE,
    ) -> InvalidationJobPage:
        """Page a project's invalidation jobs (newest first, stable tie-break)."""
        await self._ensure_project_owner(project_id, user_id)
        page, page_size = self._validate_pagination(page, page_size)
        status_value = self._normalize_status(status)
        jobs, total = await self.db_ops.list_invalidation_jobs_page(
            project_id,
            status=status_value,
            chapter_id=chapter_id,
            page=page,
            page_size=page_size,
        )
        return InvalidationJobPage(jobs=jobs, total=total, page=page, page_size=page_size)

    @staticmethod
    def _validate_pagination(page: int, page_size: int):
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValidationException("page must be a positive integer", {"page": page})
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise ValidationException("page_size must be a positive integer", {"page_size": page_size})
        if page_size > JOBS_MAX_PAGE_SIZE:
            raise ValidationException(
                "page_size exceeds the maximum", {"page_size": page_size, "max": JOBS_MAX_PAGE_SIZE}
            )
        return page, page_size

    @staticmethod
    def _normalize_status(status):
        if status is None or isinstance(status, InvalidationJobStatus):
            return status
        if not isinstance(status, str):
            raise ValidationException("invalid job status", {"status": status})
        try:
            return InvalidationJobStatus(status.strip().upper())
        except ValueError as exc:
            raise ValidationException("invalid job status", {"status": status}) from exc


def dispatch_invalidation_job(job_id: str) -> None:
    """Publish one invalidation job to Celery (best effort, **after** commit).

    A broker failure must never roll back the revision/job transaction: the job
    stays ``PENDING`` and the Beat recovery pass re-publishes it later. That is
    why this is fire-and-forget and why the persisted job row — not the Celery
    message — is the source of truth.
    """
    try:
        from config.celery_tasks import run_novel_invalidation_job_task

        run_novel_invalidation_job_task.apply_async(args=[job_id], retry=False)
    except Exception as exc:  # noqa: BLE001 - dispatch is fire-and-forget
        logger.warning("could not dispatch novel invalidation job %s: %s", job_id, exc)


async def run_invalidation_job_task_body(
    session: AsyncSession,
    job_id: Optional[str] = None,
    *,
    max_jobs: int = DEFAULT_WORKER_BATCH,
    content_store=None,
) -> dict:
    """Celery task body: claim and execute one addressed job (or a bounded batch).

    Every phase commits through the injected session, so a crash between jobs
    leaves the already-finished jobs durable and the current one leased (its
    lease expires and Beat recovers it). Fencing lives in the database: a worker
    that lost its lease cannot write anything.
    """
    service = NovelKnowledgeInvalidationService(session=session, content_store=content_store)
    executions: List[dict] = []

    async def _run_one(explicit_job_id: Optional[str]) -> bool:
        if explicit_job_id:
            claimed = await service.claim_job(explicit_job_id)
            await session.commit()
            if claimed is None:
                executions.append({"job_id": explicit_job_id, "status": "not_claimed"})
                return False
            execution = await service.execute_job(str(claimed.id), str(claimed.lease_token))
        else:
            execution = await service.run_next_job()
            if execution is None:
                return False
            await session.commit()
        await session.commit()
        executions.append(
            {
                "job_id": execution.job_id,
                "status": execution.status,
                "strategy": execution.strategy,
                "evidence_marked_stale": execution.evidence_marked_stale,
                "evidence_preserved": execution.evidence_preserved,
            }
        )
        return True

    try:
        if job_id:
            await _run_one(job_id)
        else:
            for _ in range(max(0, max_jobs)):
                if not await _run_one(None):
                    break
        return {"executions": executions, "processed": len([e for e in executions if e.get("status") != "not_claimed"])}
    except Exception:
        await session.rollback()
        raise


novel_knowledge_invalidation_service = NovelKnowledgeInvalidationService()
