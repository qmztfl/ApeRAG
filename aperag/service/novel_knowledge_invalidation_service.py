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
from aperag.novel.knowledge_models import InvalidationJobStatus, NovelKnowledgeInvalidationJob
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

    def __init__(self, session: Optional[AsyncSession] = None):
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

        try:
            result = await self.db_ops.apply_invalidation_atomic(job_id, lease_token, now=now)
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
            "invalidation job %s done (evidence=%s, entities=%s, cleared=%s)",
            job_id,
            result.evidence_marked_stale,
            result.entities_recomputed,
            result.entities_cleared,
        )
        return InvalidationExecution(
            job_id,
            INVALIDATION_EXECUTION_DONE,
            job=result.job,
            superseded_revision_ids=list(result.superseded_revision_ids),
            evidence_marked_stale=result.evidence_marked_stale,
            entities_recomputed=result.entities_recomputed,
            entities_flagged_current=result.entities_flagged_current,
            entities_cleared=result.entities_cleared,
            aliases_in_scope=result.aliases_in_scope,
            relationships_in_scope=result.relationships_in_scope,
        )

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

    # ------------------------------------------------------------------ #
    # Explicit manual retry (user facing)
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
        logger.info("invalidation job %s manually requeued by %s", job_id, user_id)
        return retried


novel_knowledge_invalidation_service = NovelKnowledgeInvalidationService()
