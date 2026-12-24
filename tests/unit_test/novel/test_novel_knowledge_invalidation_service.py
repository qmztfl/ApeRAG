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

"""Service-layer tests for the novel knowledge invalidation service (M2.3.5).

Everything runs against the real SQLAlchemy models and the M2.3.1 / M2.3.5
repositories on the shared in-memory SQLite ``novel_session`` fixture; nothing is
mocked except the deliberate fault-injection points used to prove the
transaction/fencing behaviour. The service is injected with that session, so
"atomicity" is asserted through a savepoint exactly like the repository tests do.

Concurrency note: SQLite serialises writers with a database-level lock and does
not implement ``SELECT ... FOR UPDATE``. The exclusive-claim test therefore
exercises the CAS ``UPDATE`` sequentially (the two-connection claim race lives in
``test_novel_knowledge_repositories.py``); row-lock based mutual exclusion is a
PostgreSQL-only property and is not claimed here.
"""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import event, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import aperag.service.novel_knowledge_invalidation_service as invalidation_module
from aperag.db.models import Base
from aperag.db.ops import AsyncDatabaseOps
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelInvalidationJobNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelRevisionNotFoundException,
    ValidationException,
)
from aperag.novel import repositories as novel_repositories
from aperag.novel.content_store import NovelContentStore
from aperag.novel.diff import sha256_hex
from aperag.novel.knowledge_models import (
    AnalysisSource,
    AssertionState,
    EntityAliasType,
    EvidenceValidityStatus,
    ExtractionRunStatus,
    InvalidationJobStatus,
    InvalidationStrategy,
    KnowledgeReviewStatus,
    MergeOperationType,
    NovelEntity,
    NovelEntityAlias,
    NovelEntityAliasEvidence,
    NovelEntityEvidence,
    NovelEntityMergeLog,
    NovelEntityType,
    NovelEvidence,
    NovelKnowledgeInvalidationJob,
    NovelRelationship,
    NovelRelationshipEvidence,
)
from aperag.novel.models import ChapterRevision, NovelChapter, NovelProject, RevisionSourceType
from aperag.novel.repositories import INVALIDATION_APPLY_LEASE_LOST, INVALIDATION_APPLY_NOT_FOUND
from aperag.objectstore.local import AsyncLocal, LocalConfig
from aperag.service.chapter_revision_service import ChapterRevisionService
from aperag.service.novel_entity_service import NovelEntityService
from aperag.service.novel_knowledge_invalidation_service import (
    INVALIDATION_EXECUTION_DONE,
    INVALIDATION_EXECUTION_FAILED,
    INVALIDATION_EXECUTION_FAILED_PERMANENTLY,
    INVALIDATION_EXECUTION_LEASE_LOST,
    INVALIDATION_EXECUTION_NOT_FOUND,
    NovelKnowledgeInvalidationService,
    run_invalidation_job_task_body,
)
from aperag.service.novel_project_service import NovelProjectService
from aperag.utils.utils import utc_now

USER = "user1"
OTHER_USER = "user2"


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def db_ops(novel_session):
    return AsyncDatabaseOps(novel_session)


@pytest.fixture
def service(novel_session):
    return NovelKnowledgeInvalidationService(session=novel_session)


@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


@pytest.fixture
def entity_service(novel_session):
    return NovelEntityService(session=novel_session)


def _seconds(value: int) -> timedelta:
    return timedelta(seconds=value)


async def _make_project(project_service, user_id=USER, title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_entity(entity_service, project_id, name, user_id=USER, **values):
    return await entity_service.create_entity(
        project_id, user_id, entity_type=NovelEntityType.CHARACTER, name=name, **values
    )


async def _make_chapter(db_ops, project_id, number=1):
    return await db_ops.create_novel_chapter(
        NovelChapter(project_id=project_id, chapter_number=number, title=f"Chapter {number}")
    )


async def _make_revision(db_ops, chapter_id, number, base_revision_id=None):
    return await db_ops.create_chapter_revision(
        ChapterRevision(
            chapter_id=chapter_id,
            revision_number=number,
            content_hash=f"hash-{chapter_id}-{number}",
            content_path=f"chapter/{chapter_id}/{number}.md",
            content_format="markdown",
            word_count=10,
            source_type=RevisionSourceType.MANUAL,
            base_revision_id=base_revision_id,
        )
    )


async def _promote_current(db_ops, chapter, revision):
    return await db_ops.update_novel_chapter(chapter.id, chapter.project_id, {"current_revision_id": revision.id})


async def _make_chapter_chain(db_ops, project_id, revisions=3, number=1):
    """Create ``revisions`` chained revisions and promote the newest to current."""
    chapter = await _make_chapter(db_ops, project_id, number=number)
    chain = []
    base_revision_id = None
    for index in range(revisions):
        revision = await _make_revision(db_ops, chapter.id, index + 1, base_revision_id=base_revision_id)
        chain.append(revision)
        base_revision_id = revision.id
    await _promote_current(db_ops, chapter, chain[-1])
    return chapter, chain


async def _make_revision_evidence(db_ops, project_id, chapter, revision, tag):
    return await db_ops.create_novel_evidence(
        NovelEvidence(
            project_id=project_id,
            chapter_id=chapter.id,
            revision_id=revision.id,
            quote_hash=f"quote-{tag}",
            analysis_source=AnalysisSource.HUMAN_MANUAL,
        )
    )


async def _make_mirror_evidence(db_ops, project_id, chapter, tag):
    """Chapter-scoped mirror-document evidence: no revision, but a document id."""
    return await db_ops.create_novel_evidence(
        NovelEvidence(
            project_id=project_id,
            chapter_id=chapter.id,
            document_id="doc-mirror",
            quote_hash=f"quote-{tag}",
            analysis_source=AnalysisSource.HUMAN_MANUAL,
        )
    )


async def _fresh(session, model, row_id):
    """Re-read one row through ``populate_existing`` (Core updates bypass the identity map)."""
    result = await session.execute(select(model).where(model.id == row_id).execution_options(populate_existing=True))
    return result.scalars().one()


async def _link_entity_evidence(db_ops, project_id, entity_id, evidence_id):
    return await db_ops.create_link(
        NovelEntityEvidence(project_id=project_id, entity_id=entity_id, evidence_id=evidence_id)
    )


async def _claim_and_execute(service, job_id, **kwargs):
    claim = await service.claim_job(job_id)
    assert claim is not None and claim.lease_token
    return claim, await service.execute_job(job_id, claim.lease_token, **kwargs)


# --------------------------------------------------------------------------- #
# Job basics
# --------------------------------------------------------------------------- #


async def test_enqueue_is_idempotent_and_joins_existing_job(service, project_service, db_ops):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)

    first = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    second = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )

    assert first.id == second.id
    assert first.status == InvalidationJobStatus.PENDING
    assert first.attempt_count == 0
    assert first.base_revision_id == chain[0].id and first.target_revision_id == chain[1].id
    assert [job.id for job in await service.list_jobs(project.id, USER)] == [first.id]


async def test_jobs_are_isolated_per_project_and_owner(service, project_service, db_ops):
    project = await _make_project(project_service)
    other_project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=1)
    other_chapter, other_chain = await _make_chapter_chain(db_ops, other_project.id, revisions=1)

    job = await service.enqueue_invalidation(project.id, USER, chapter_id=chapter.id, target_revision_id=chain[0].id)
    other_job = await service.enqueue_invalidation(
        other_project.id, USER, chapter_id=other_chapter.id, target_revision_id=other_chain[0].id
    )

    assert [row.id for row in await service.list_jobs(project.id, USER)] == [job.id]
    assert [row.id for row in await service.list_jobs(other_project.id, USER)] == [other_job.id]
    assert (await service.get_job(job.id, USER)).id == job.id

    with pytest.raises(NovelProjectNotFoundException):
        await service.list_jobs(project.id, OTHER_USER)
    with pytest.raises(NovelProjectNotFoundException):
        await service.get_job(job.id, OTHER_USER)
    with pytest.raises(NovelProjectNotFoundException):
        await service.enqueue_invalidation(
            project.id, OTHER_USER, chapter_id=chapter.id, target_revision_id=chain[0].id
        )
    with pytest.raises(NovelInvalidationJobNotFoundException):
        await service.get_job("missing-job-id", USER)
    with pytest.raises(ValidationException):
        await service.list_jobs(project.id, USER, status="PENDING")


async def test_enqueue_validates_chapter_and_revision_arguments(service, project_service, db_ops):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    _other_chapter, other_chain = await _make_chapter_chain(db_ops, project.id, revisions=1, number=2)

    with pytest.raises(NovelChapterNotFoundException):
        await service.enqueue_invalidation(
            project.id, USER, chapter_id="missing-chapter", target_revision_id=chain[0].id
        )
    with pytest.raises(NovelRevisionNotFoundException):
        await service.enqueue_invalidation(
            project.id, USER, chapter_id=chapter.id, target_revision_id=other_chain[0].id
        )
    with pytest.raises(NovelInvalidOperationException):
        await service.enqueue_invalidation(
            project.id,
            USER,
            chapter_id=chapter.id,
            target_revision_id=chain[1].id,
            base_revision_id=other_chain[0].id,
        )
    with pytest.raises(NovelInvalidOperationException):
        await service.enqueue_invalidation(
            project.id,
            USER,
            chapter_id=chapter.id,
            target_revision_id=chain[1].id,
            base_revision_id=chain[1].id,
        )

    # The chapter belongs to another project: it must look missing, not writable.
    other_project = await _make_project(project_service)
    with pytest.raises(NovelChapterNotFoundException):
        await service.enqueue_invalidation(
            other_project.id, USER, chapter_id=chapter.id, target_revision_id=chain[0].id
        )
    assert await service.list_jobs(other_project.id, USER) == []


async def test_enqueue_enforces_the_direct_base_revision_relation(service, project_service, db_ops):
    project = await _make_project(project_service)
    chapter = await _make_chapter(db_ops, project.id)
    r1 = await _make_revision(db_ops, chapter.id, 1)
    r2 = await _make_revision(db_ops, chapter.id, 2, base_revision_id=r1.id)
    r3 = await _make_revision(db_ops, chapter.id, 3, base_revision_id=r2.id)
    await _promote_current(db_ops, chapter, r3)

    # The direct relation is accepted and stays idempotent.
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=r3.id, base_revision_id=r2.id
    )
    assert job.base_revision_id == r2.id
    repeated = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=r3.id, base_revision_id=r2.id
    )
    assert repeated.id == job.id

    claim = await service.claim_job(job.id)
    claim_token = claim.lease_token
    jobs_before = [row.id for row in await service.list_jobs(project.id, USER)]

    # r3 replaced r2, so an older sibling (r1) is not a valid base.
    with pytest.raises(NovelInvalidOperationException) as mismatch:
        await service.enqueue_invalidation(
            project.id, USER, chapter_id=chapter.id, target_revision_id=r3.id, base_revision_id=r1.id
        )
    assert "direct base revision" in str(mismatch.value)
    assert mismatch.value.details["expected_base_revision_id"] == r2.id
    assert mismatch.value.details["base_revision_id"] == r1.id

    # A target that has a base must not be enqueued as if it were a first save.
    with pytest.raises(NovelInvalidOperationException):
        await service.enqueue_invalidation(project.id, USER, chapter_id=chapter.id, target_revision_id=r2.id)
    # ...and a first save must not claim a base at all.
    with pytest.raises(NovelInvalidOperationException) as first_save:
        await service.enqueue_invalidation(
            project.id, USER, chapter_id=chapter.id, target_revision_id=r1.id, base_revision_id=r2.id
        )
    assert first_save.value.details["expected_base_revision_id"] is None

    # A rejected enqueue never inserts a job nor touches the leased one.
    assert [row.id for row in await service.list_jobs(project.id, USER)] == jobs_before
    stored_job = await service.get_job(job.id, USER)
    assert stored_job.status == InvalidationJobStatus.RUNNING
    assert stored_job.attempt_count == 1
    assert stored_job.lease_token == claim_token
    # Replaying the valid request still returns the same leased job.
    assert (
        await service.enqueue_invalidation(
            project.id, USER, chapter_id=chapter.id, target_revision_id=r3.id, base_revision_id=r2.id
        )
    ).id == job.id

    # A real first save is accepted with no base.
    first_save_job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=r1.id
    )
    assert first_save_job.base_revision_id is None

    # Project isolation is unaffected.
    other_project = await _make_project(project_service)
    assert await service.list_jobs(other_project.id, USER) == []


async def test_repository_enqueue_rejects_a_mismatched_base_without_inserting(service, project_service, db_ops):
    """The atomic enqueue is guarded too, so no caller can bypass the service check."""
    project = await _make_project(project_service)
    chapter = await _make_chapter(db_ops, project.id)
    r1 = await _make_revision(db_ops, chapter.id, 1)
    r2 = await _make_revision(db_ops, chapter.id, 2, base_revision_id=r1.id)
    r3 = await _make_revision(db_ops, chapter.id, 3, base_revision_id=r2.id)

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=r3.id, base_revision_id=r2.id
    )

    with pytest.raises(ValueError, match="not the direct base"):
        await db_ops.enqueue_invalidation_job_atomic(project.id, chapter.id, r3.id, r1.id)
    with pytest.raises(ValueError, match="not the direct base"):
        await db_ops.enqueue_invalidation_job_atomic(project.id, chapter.id, r2.id, None)

    assert [row.id for row in await service.list_jobs(project.id, USER)] == [job.id]


# --------------------------------------------------------------------------- #
# Claim
# --------------------------------------------------------------------------- #


async def test_claim_is_exclusive_and_increments_attempts(service, project_service, db_ops):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )

    claimed = await service.claim_job(job.id, lease_seconds=60)

    assert claimed.status == InvalidationJobStatus.RUNNING
    assert claimed.attempt_count == 1
    assert claimed.lease_token and len(claimed.lease_token) == 32
    assert claimed.started_at is not None
    assert claimed.lease_expires_at > claimed.started_at

    # A second worker cannot lease a RUNNING job, and a DONE job stays unclaimable.
    assert await service.claim_job(job.id, lease_seconds=60) is None
    assert await db_ops.complete_invalidation_job(job.id, claimed.lease_token) is True
    assert await service.claim_job(job.id, lease_seconds=60) is None

    with pytest.raises(ValidationException):
        await service.claim_job(job.id, lease_seconds=0)


async def test_claim_next_job_skips_the_job_owned_by_another_worker(service, project_service, db_ops):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=3)
    first = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    second = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[2].id, base_revision_id=chain[1].id
    )

    # Worker A leases the older job directly; the scan must hand out the other one.
    leased = await service.claim_job(first.id)
    assert leased is not None

    claimed = await service.claim_next_job()
    assert claimed is not None and claimed.id == second.id
    assert claimed.lease_token != leased.lease_token
    assert await service.claim_next_job() is None


async def test_claim_rotates_the_lease_token_on_retry(service, project_service, db_ops):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    first_claim = await service.claim_job(job.id)
    first_token = first_claim.lease_token
    assert (
        await db_ops.fail_invalidation_job(job.id, first_token, "temporary", next_retry_at=utc_now() - _seconds(1))
        is True
    )

    retry_claim = await service.claim_job(job.id)
    assert retry_claim.attempt_count == 2
    assert retry_claim.lease_token != first_token
    assert await db_ops.complete_invalidation_job(job.id, first_token) is False


async def test_concurrent_workers_claim_exactly_one_job(tmp_path):
    """Two independent workers race for one job: exactly one lease is granted.

    SQLite serialises writers with a file lock and has no ``SELECT ... FOR
    UPDATE``, so this exercises the CAS ``UPDATE`` alone; PostgreSQL additionally
    holds the job row lock for the whole apply transaction.
    """
    db_path = tmp_path / "service-claim-race.sqlite"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}", connect_args={"timeout": 10})
    event.listen(
        engine.sync_engine,
        "connect",
        lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"),
    )
    table_names = (
        "novel_project",
        "novel_volume",
        "novel_import_job",
        "novel_chapter",
        "chapter_revision",
        "novel_knowledge_invalidation_job",
    )
    tables = [Base.metadata.tables[name] for name in table_names]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables))

    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            project = NovelProject(user_id=USER, title="Race")
            session.add(project)
            await session.flush()
            chapter = NovelChapter(project_id=project.id, chapter_number=1, title="Race")
            session.add(chapter)
            await session.flush()
            revision = ChapterRevision(
                chapter_id=chapter.id,
                revision_number=1,
                content_hash="race-hash",
                source_type=RevisionSourceType.MANUAL,
            )
            session.add(revision)
            await session.flush()
            job = NovelKnowledgeInvalidationJob(
                project_id=project.id, chapter_id=chapter.id, target_revision_id=revision.id
            )
            session.add(job)
            await session.commit()
            job_id = job.id

        barrier = asyncio.Barrier(2)

        async def _worker():
            async with AsyncSession(engine, expire_on_commit=False) as session:
                async with session.begin():
                    await barrier.wait()
                    return await NovelKnowledgeInvalidationService(session=session).claim_job(job_id)

        results = await asyncio.gather(_worker(), _worker())
        winners = [result for result in results if result is not None]
        assert len(winners) == 1
        assert winners[0].status == InvalidationJobStatus.RUNNING
        assert winners[0].attempt_count == 1
        assert results.count(None) == 1
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------- #
# Lease / fencing
# --------------------------------------------------------------------------- #


async def test_renew_lease_requires_a_live_token(service, project_service, db_ops, novel_session):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    start = utc_now()
    claim = await service.claim_job(job.id, lease_seconds=60, now=start)
    original_expiry = claim.lease_expires_at

    assert await service.renew_lease(job.id, "wrong-token", now=start) is False
    assert await service.renew_lease(job.id, claim.lease_token, lease_seconds=120, now=start) is True
    renewed = await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)
    assert renewed.lease_expires_at > original_expiry

    # An expired lease is not renewable: the job may already belong to someone else.
    assert await service.renew_lease(job.id, claim.lease_token, lease_seconds=60, now=start + _seconds(121)) is False
    with pytest.raises(ValidationException):
        await service.renew_lease(job.id, "", now=start)


async def test_expired_lease_cannot_commit_a_result(service, project_service, db_ops, novel_session):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[0], "expired")
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    start = utc_now()
    claim = await service.claim_job(job.id, lease_seconds=1, now=start)

    execution = await service.execute_job(job.id, claim.lease_token, now=start + _seconds(2))
    assert execution.status == INVALIDATION_EXECUTION_LEASE_LOST
    assert (await _fresh(novel_session, NovelEvidence, evidence.id)).validity_status == EvidenceValidityStatus.VALID
    assert (await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)).status == InvalidationJobStatus.RUNNING


async def test_stale_worker_cannot_commit_after_recovery(service, project_service, db_ops, novel_session):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[0], "fencing")
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    start = utc_now()
    stale_claim = await service.claim_job(job.id, lease_seconds=60, now=start)
    stale_token = stale_claim.lease_token

    # The worker crashed: the lease expires and a scanner hands the job back.
    recovered = await service.recover_expired_jobs(now=start + _seconds(61))
    assert [row.id for row in recovered] == [job.id]
    assert recovered[0].status == InvalidationJobStatus.PENDING
    assert recovered[0].lease_token is None

    new_claim = await service.claim_job(job.id, now=start + _seconds(61))
    new_token = new_claim.lease_token
    assert new_token != stale_token

    stale_execution = await service.execute_job(job.id, stale_token, now=start + _seconds(62))
    assert stale_execution.status == INVALIDATION_EXECUTION_LEASE_LOST
    assert (await _fresh(novel_session, NovelEvidence, evidence.id)).validity_status == EvidenceValidityStatus.VALID
    assert await db_ops.complete_invalidation_job(job.id, stale_token) is False

    fresh_execution = await service.execute_job(job.id, new_token, now=start + _seconds(62))
    assert fresh_execution.status == INVALIDATION_EXECUTION_DONE
    assert (await _fresh(novel_session, NovelEvidence, evidence.id)).validity_status == EvidenceValidityStatus.STALE


async def test_recovery_does_not_retry_exhausted_jobs(service, project_service, db_ops):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    start = utc_now()
    await service.claim_job(job.id, lease_seconds=1, now=start)

    # max_attempts defaults to 5, so the first recovery requeues instead of failing.
    recovered = await service.recover_expired_jobs(now=start + _seconds(2))
    assert recovered[0].status == InvalidationJobStatus.PENDING
    assert recovered[0].attempt_count == 1

    exhausted = await db_ops.create_invalidation_job(
        NovelKnowledgeInvalidationJob(
            project_id=project.id,
            chapter_id=chapter.id,
            target_revision_id=chain[0].id,
            base_revision_id=None,
            max_attempts=1,
        )
    )
    await service.claim_job(exhausted.id, lease_seconds=1, now=start)
    recovered = await service.recover_expired_jobs(now=start + _seconds(2))
    assert [row.id for row in recovered] == [exhausted.id]
    assert recovered[0].status == InvalidationJobStatus.FAILED
    assert recovered[0].finished_at is not None
    assert await service.claim_job(exhausted.id, now=start + _seconds(3)) is None
    # Nothing is left to recover, so the scan is repeatable.
    assert await service.recover_expired_jobs(now=start + _seconds(4)) == []


# --------------------------------------------------------------------------- #
# Retry
# --------------------------------------------------------------------------- #


async def test_transient_failure_is_recorded_with_backoff(service, project_service, db_ops, novel_session, monkeypatch):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("scope computation exploded")

    monkeypatch.setattr(novel_repositories, "resolve_superseded_revision_ids", _boom)

    start = utc_now()
    claim = await service.claim_job(job.id, now=start)
    execution = await service.execute_job(job.id, claim.lease_token, now=start, retry_delay_seconds=30)

    assert execution.status == INVALIDATION_EXECUTION_FAILED
    assert "exploded" in execution.error
    stored = await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)
    assert stored.status == InvalidationJobStatus.PENDING
    assert stored.attempt_count == 1
    assert "exploded" in stored.last_error
    assert stored.lease_token is None and stored.lease_expires_at is None
    assert stored.next_retry_at is not None

    # Back-off is honoured: not claimable before ``next_retry_at``, claimable after.
    assert await service.claim_job(job.id, now=start) is None
    assert await service.claim_job(job.id, now=start + _seconds(31)) is not None


async def test_broken_revision_chain_fails_permanently(service, project_service, db_ops, novel_session):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=3)
    evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[1], "cycle")
    # Corrupt the chain into a cycle (r1 -> r2 -> r1, target r3): the scope of
    # "what r3 replaced" becomes undeterminable.
    await novel_session.execute(
        update(ChapterRevision)
        .where(ChapterRevision.id == chain[0].id)
        .values(base_revision_id=chain[1].id)
        .execution_options(synchronize_session=False)
    )

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[2].id, base_revision_id=chain[1].id
    )

    claim, execution = await _claim_and_execute(service, job.id)

    assert execution.status == INVALIDATION_EXECUTION_FAILED_PERMANENTLY
    assert "cycle" in execution.error
    stored = await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)
    assert stored.status == InvalidationJobStatus.FAILED
    assert stored.attempt_count == stored.max_attempts
    assert "cycle" in stored.last_error
    assert stored.finished_at is not None and stored.lease_token is None
    assert (await _fresh(novel_session, NovelEvidence, evidence.id)).validity_status == EvidenceValidityStatus.VALID

    # Neither the scan nor a claim may pick an exhausted job up again.
    assert await service.claim_job(job.id) is None
    assert await service.claim_next_job() is None


async def test_manual_retry_requeues_a_failed_job_without_duplicating_it(
    service, project_service, db_ops, novel_session
):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    job = await db_ops.create_invalidation_job(
        NovelKnowledgeInvalidationJob(
            project_id=project.id,
            chapter_id=chapter.id,
            target_revision_id=chain[1].id,
            base_revision_id=chain[0].id,
            max_attempts=1,
        )
    )
    claim = await service.claim_job(job.id)
    # The single allowed attempt fails: the job is pinned to FAILED.
    assert await db_ops.fail_invalidation_job(job.id, claim.lease_token, "database went away") is True
    assert (await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)).status == (InvalidationJobStatus.FAILED)

    retried = await service.retry_failed_job(job.id, USER)

    assert retried.status == InvalidationJobStatus.PENDING
    assert retried.attempt_count == 0
    assert retried.lease_token is None and retried.lease_expires_at is None
    assert retried.finished_at is None
    assert retried.last_error == "database went away"  # the failure record survives the retry
    assert [row.id for row in await service.list_jobs(project.id, USER)] == [job.id]  # no duplicate job

    # The requeued job is claimable again and completes on a clean run.
    reclaimed = await service.claim_job(job.id)
    assert reclaimed.attempt_count == 1
    execution = await service.execute_job(job.id, reclaimed.lease_token)
    assert execution.status == INVALIDATION_EXECUTION_DONE
    assert (await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)).status == (InvalidationJobStatus.DONE)


async def test_manual_retry_rejects_jobs_that_are_not_failed(service, project_service, db_ops, novel_session):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=3)
    pending = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    running = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[2].id, base_revision_id=chain[1].id
    )

    with pytest.raises(NovelInvalidOperationException):
        await service.retry_failed_job(pending.id, USER)
    await service.claim_job(running.id)
    with pytest.raises(NovelInvalidOperationException):
        await service.retry_failed_job(running.id, USER)

    _, execution = await _claim_and_execute(service, pending.id)
    assert execution.status == INVALIDATION_EXECUTION_DONE
    with pytest.raises(NovelInvalidOperationException):
        await service.retry_failed_job(pending.id, USER)

    # A foreign owner cannot even see the job.
    with pytest.raises(NovelProjectNotFoundException):
        await service.retry_failed_job(running.id, OTHER_USER)
    with pytest.raises(NovelInvalidationJobNotFoundException):
        await service.retry_failed_job("missing-job-id", USER)


# --------------------------------------------------------------------------- #
# Invalidation scope
# --------------------------------------------------------------------------- #


async def test_compute_invalidation_scope_walks_the_base_revision_chain(
    service, project_service, db_ops, novel_session
):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=3)

    assert await service.compute_invalidation_scope(
        project.id, USER, chapter_id=chapter.id, base_revision_id=chain[2].id
    ) == [chain[2].id, chain[1].id, chain[0].id]
    assert await service.compute_invalidation_scope(
        project.id, USER, chapter_id=chapter.id, base_revision_id=chain[0].id
    ) == [chain[0].id]
    assert (
        await service.compute_invalidation_scope(project.id, USER, chapter_id=chapter.id, base_revision_id=None) == []
    )

    # An anomalous chain is reported, never guessed around.
    await novel_session.execute(
        update(ChapterRevision)
        .where(ChapterRevision.id == chain[0].id)
        .values(base_revision_id=chain[2].id)
        .execution_options(synchronize_session=False)
    )
    with pytest.raises(NovelInvalidOperationException) as excinfo:
        await service.compute_invalidation_scope(project.id, USER, chapter_id=chapter.id, base_revision_id=chain[2].id)
    assert "chain" in str(excinfo.value)


async def test_execute_invalidates_only_the_base_chain_revisions(
    service, project_service, entity_service, db_ops, novel_session
):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=3)
    other_chapter, other_chain = await _make_chapter_chain(db_ops, project.id, revisions=1, number=2)

    superseded_old = await _make_revision_evidence(db_ops, project.id, chapter, chain[0], "old")
    superseded_base = await _make_revision_evidence(db_ops, project.id, chapter, chain[1], "base")
    current_body = await _make_revision_evidence(db_ops, project.id, chapter, chain[2], "current")
    mirror = await _make_mirror_evidence(db_ops, project.id, chapter, "mirror")
    unrelated = await _make_revision_evidence(db_ops, project.id, other_chapter, other_chain[0], "unrelated")

    entity = await _make_entity(entity_service, project.id, "Alice")
    await _link_entity_evidence(db_ops, project.id, entity.id, superseded_old.id)
    await _link_entity_evidence(db_ops, project.id, entity.id, current_body.id)

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[2].id, base_revision_id=chain[1].id
    )
    _, execution = await _claim_and_execute(service, job.id)

    assert execution.status == INVALIDATION_EXECUTION_DONE
    assert execution.superseded_revision_ids == [chain[1].id, chain[0].id]
    assert execution.evidence_marked_stale == 3  # chain[1], chain[0] and the mirror document evidence

    reason = f"superseded by revision {chain[2].id}"
    for stale in (superseded_old, superseded_base, mirror):
        stored = await _fresh(novel_session, NovelEvidence, stale.id)
        assert stored.validity_status == EvidenceValidityStatus.STALE
        assert stored.stale_reason == reason
        assert stored.stale_at is not None
        assert stored.invalidated_reason is None and stored.invalidated_at is None
        assert stored.quote_hash == stale.quote_hash  # the evidence anchor is never rewritten
        assert stored.gmt_deleted is None

    # The target revision and later revisions keep their valid evidence.
    assert (await _fresh(novel_session, NovelEvidence, current_body.id)).validity_status == (
        EvidenceValidityStatus.VALID
    )
    # Another chapter is out of scope.
    assert (await _fresh(novel_session, NovelEvidence, unrelated.id)).validity_status == (EvidenceValidityStatus.VALID)
    # Evidence rows, revision history and evidence links are all preserved.
    assert len(await db_ops.list_evidence_by_chapter(project.id, chapter.id)) == 4
    assert len(await db_ops.list_links_by_target(entity.id, project.id)) == 2
    revisions = await db_ops.list_chapter_revisions_for_chain(chapter.id)
    assert [revision.id for revision in revisions] == [item.id for item in chain]
    assert all(revision.gmt_created is not None for revision in revisions)


async def test_execute_ignores_revision_number_ordering(service, project_service, db_ops, novel_session):
    """A restore makes ``r3`` descend from ``r1``; ``r2`` must stay untouched."""
    project = await _make_project(project_service)
    chapter = await _make_chapter(db_ops, project.id)
    r1 = await _make_revision(db_ops, chapter.id, 1)
    r2 = await _make_revision(db_ops, chapter.id, 2, base_revision_id=r1.id)
    r3 = await _make_revision(db_ops, chapter.id, 3, base_revision_id=r1.id)  # restore of r1
    await _promote_current(db_ops, chapter, r3)

    on_r1 = await _make_revision_evidence(db_ops, project.id, chapter, r1, "on-r1")
    on_r2 = await _make_revision_evidence(db_ops, project.id, chapter, r2, "on-r2")
    on_r3 = await _make_revision_evidence(db_ops, project.id, chapter, r3, "on-r3")

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=r3.id, base_revision_id=r1.id
    )
    _, execution = await _claim_and_execute(service, job.id)

    assert execution.superseded_revision_ids == [r1.id]
    assert (await _fresh(novel_session, NovelEvidence, on_r1.id)).validity_status == EvidenceValidityStatus.STALE
    # r2 has a *smaller* revision number than the target, yet its evidence is valid.
    assert (await _fresh(novel_session, NovelEvidence, on_r2.id)).validity_status == EvidenceValidityStatus.VALID
    assert (await _fresh(novel_session, NovelEvidence, on_r3.id)).validity_status == EvidenceValidityStatus.VALID


async def test_execute_recomputes_has_current_evidence(service, project_service, entity_service, db_ops, novel_session):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    stale_evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[0], "stale")
    current_evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[1], "current")
    mirror = await _make_mirror_evidence(db_ops, project.id, chapter, "mirror")

    frozen = await _make_entity(entity_service, project.id, "Frozen")
    alive = await _make_entity(entity_service, project.id, "Alive")
    document_only = await _make_entity(entity_service, project.id, "DocumentOnly")
    confirmed = await _make_entity(
        entity_service,
        project.id,
        "Confirmed",
        review_status=KnowledgeReviewStatus.CONFIRMED,
    )
    await db_ops.update_novel_entity(confirmed.id, project.id, {"has_current_evidence": True})

    await _link_entity_evidence(db_ops, project.id, frozen.id, stale_evidence.id)
    await _link_entity_evidence(db_ops, project.id, alive.id, current_evidence.id)
    await _link_entity_evidence(db_ops, project.id, document_only.id, mirror.id)
    await _link_entity_evidence(db_ops, project.id, confirmed.id, stale_evidence.id)

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    _, execution = await _claim_and_execute(service, job.id)

    assert execution.status == INVALIDATION_EXECUTION_DONE
    assert execution.entities_recomputed == 4
    assert execution.entities_flagged_current == 1
    assert execution.entities_cleared == 1

    assert (await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)).status == (InvalidationJobStatus.DONE)
    frozen = await _fresh(novel_session, NovelEntity, frozen.id)
    assert frozen.has_current_evidence is False
    alive = await _fresh(novel_session, NovelEntity, alive.id)
    assert alive.has_current_evidence is True
    document_only = await _fresh(novel_session, NovelEntity, document_only.id)
    assert document_only.has_current_evidence is False
    confirmed = await _fresh(novel_session, NovelEntity, confirmed.id)
    assert confirmed.has_current_evidence is False
    # Human review decisions survive the recompute.
    assert confirmed.review_status == KnowledgeReviewStatus.CONFIRMED


async def test_execute_preserves_merge_state_assertion_states_and_evidence_chain(
    service, project_service, entity_service, db_ops, novel_session
):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[0], "merged")

    source = await _make_entity(entity_service, project.id, "Ailin")
    target = await _make_entity(entity_service, project.id, "Ailin Prime")
    await db_ops.update_novel_entity(
        source.id, project.id, {"review_status": KnowledgeReviewStatus.MERGED, "merged_into_entity_id": target.id}
    )
    merge_log = await db_ops.create_novel_entity_merge_log(
        NovelEntityMergeLog(
            project_id=project.id,
            source_entity_id=source.id,
            target_entity_id=target.id,
            merge_type=MergeOperationType.MANUAL_MERGE,
            reason="same person",
        )
    )

    historical_alias = await db_ops.create_novel_entity_alias(
        NovelEntityAlias(
            project_id=project.id,
            entity_id=source.id,
            alias_type=EntityAliasType.FORMER_NAME,
            alias_text="Old Name",
            normalized_alias="old name",
        )
    )
    current_alias = await db_ops.create_novel_entity_alias(
        NovelEntityAlias(
            project_id=project.id,
            entity_id=source.id,
            alias_type=EntityAliasType.ALIAS,
            alias_text="Ailin",
            normalized_alias="ailin",
        )
    )
    await db_ops.supersede_novel_entity_alias(historical_alias.id, project.id, current_alias.id)

    historical_relationship = await db_ops.create_novel_relationship(
        NovelRelationship(
            project_id=project.id,
            relationship_type="ALLY",
            source_entity_id=source.id,
            target_entity_id=target.id,
            assertion_key="key-old",
        )
    )
    current_relationship = await db_ops.create_novel_relationship(
        NovelRelationship(
            project_id=project.id,
            relationship_type="FRIEND",
            source_entity_id=source.id,
            target_entity_id=target.id,
            assertion_key="key-new",
        )
    )
    await db_ops.supersede_novel_relationship(historical_relationship.id, project.id, current_relationship.id)

    await _link_entity_evidence(db_ops, project.id, source.id, evidence.id)
    await db_ops.create_link(
        NovelEntityAliasEvidence(project_id=project.id, alias_id=historical_alias.id, evidence_id=evidence.id)
    )
    await db_ops.create_link(
        NovelRelationshipEvidence(
            project_id=project.id, relationship_id=historical_relationship.id, evidence_id=evidence.id
        )
    )

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    _, execution = await _claim_and_execute(service, job.id)

    assert execution.status == INVALIDATION_EXECUTION_DONE
    assert execution.aliases_in_scope == 1 and execution.relationships_in_scope == 1

    stored_source = await _fresh(novel_session, NovelEntity, source.id)
    assert stored_source.review_status == KnowledgeReviewStatus.MERGED
    assert stored_source.merged_into_entity_id == target.id

    stored_alias = await _fresh(novel_session, NovelEntityAlias, historical_alias.id)
    assert stored_alias.state == AssertionState.SUPERSEDED
    assert stored_alias.superseded_by_alias_id == current_alias.id

    stored_relationship = await _fresh(novel_session, NovelRelationship, historical_relationship.id)
    assert stored_relationship.state == AssertionState.SUPERSEDED
    assert stored_relationship.superseded_by_relationship_id == current_relationship.id

    assert (await _fresh(novel_session, NovelEntityMergeLog, merge_log.id)).target_entity_id == target.id
    assert len(await db_ops.list_links_by_evidence(evidence.id, project.id)) == 3


async def test_execute_is_idempotent(service, project_service, db_ops, novel_session):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[0], "repeat")

    first = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    _, first_execution = await _claim_and_execute(service, first.id)
    assert first_execution.evidence_marked_stale == 1
    assert (await _fresh(novel_session, NovelEvidence, evidence.id)).validity_status == EvidenceValidityStatus.STALE

    # A DONE job is outside the active partial unique index, so a second body
    # change for the same target can be enqueued and replayed.
    second = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    assert second.id != first.id
    _, second_execution = await _claim_and_execute(service, second.id)

    assert second_execution.status == INVALIDATION_EXECUTION_DONE
    assert second_execution.evidence_marked_stale == 0
    assert second_execution.entities_flagged_current == 0
    assert second_execution.entities_cleared == 0
    stored = await _fresh(novel_session, NovelEvidence, evidence.id)
    assert stored.validity_status == EvidenceValidityStatus.STALE
    assert stored.stale_reason == f"superseded by revision {chain[1].id}"


async def test_first_save_invalidates_nothing(service, project_service, db_ops, novel_session):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=1)
    revision_evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[0], "first")
    mirror = await _make_mirror_evidence(db_ops, project.id, chapter, "first-mirror")

    job = await service.enqueue_invalidation(project.id, USER, chapter_id=chapter.id, target_revision_id=chain[0].id)
    _, execution = await _claim_and_execute(service, job.id)

    assert execution.status == INVALIDATION_EXECUTION_DONE
    assert execution.superseded_revision_ids == []
    assert execution.evidence_marked_stale == 0
    assert (await _fresh(novel_session, NovelEvidence, revision_evidence.id)).validity_status == (
        EvidenceValidityStatus.VALID
    )
    assert (await _fresh(novel_session, NovelEvidence, mirror.id)).validity_status == EvidenceValidityStatus.VALID


# --------------------------------------------------------------------------- #
# Atomicity
# --------------------------------------------------------------------------- #


async def test_failed_apply_rolls_back_knowledge_and_job_state(
    service, project_service, entity_service, db_ops, novel_session, monkeypatch
):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[0], "atomic")
    entity = await _make_entity(entity_service, project.id, "Atomic")
    await _link_entity_evidence(db_ops, project.id, entity.id, evidence.id)

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    claim = await service.claim_job(job.id)
    assert claim is not None and claim.lease_token
    claim_token = claim.lease_token

    async def _boom(*args, **kwargs):
        raise RuntimeError("recompute exploded")

    monkeypatch.setattr(novel_repositories, "_recompute_entity_evidence_flags", _boom)

    # The failure happens *after* the evidence downgrade: the savepoint rollback
    # must undo it, so no partial invalidation is ever committed.
    with pytest.raises(RuntimeError, match="recompute exploded"):
        async with novel_session.begin_nested():
            await db_ops.apply_invalidation_atomic(job.id, claim_token)

    stored_evidence = await _fresh(novel_session, NovelEvidence, evidence.id)
    assert stored_evidence.validity_status == EvidenceValidityStatus.VALID
    assert stored_evidence.stale_reason is None and stored_evidence.stale_at is None

    stored_job = await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)
    assert stored_job.status == InvalidationJobStatus.RUNNING
    assert stored_job.lease_token == claim_token
    assert stored_job.finished_at is None


async def test_apply_reports_missing_job_and_lost_lease(service, project_service, db_ops):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )

    assert (await db_ops.apply_invalidation_atomic("missing-job-id", "token")).status == (INVALIDATION_APPLY_NOT_FOUND)
    assert (await db_ops.apply_invalidation_atomic(job.id, "token")).status == INVALIDATION_APPLY_LEASE_LOST

    with pytest.raises(ValidationException):
        await service.execute_job(job.id, "")
    assert (await service.execute_job("missing-job-id", "token")).status == INVALIDATION_EXECUTION_NOT_FOUND


# --------------------------------------------------------------------------- #
# M2.7.5a: revision save wiring, diff scope, worker and recovery
# --------------------------------------------------------------------------- #


class _NoopDocumentSync:
    """Keep the revision-save tests hermetic: no mirror Document is written."""

    async def sync_chapter_document(self, **kwargs):
        return None


@pytest.fixture
def content_store(tmp_path):
    return NovelContentStore(store=AsyncLocal(LocalConfig(root_dir=str(tmp_path))))


async def _make_body_chain(db_ops, content_store, project_id, bodies, number=1):
    """Create one chapter whose revisions hold real body objects (diff readable)."""
    chapter = await _make_chapter(db_ops, project_id, number=number)
    chain = []
    base_revision_id = None
    for index, body in enumerate(bodies):
        content_hash = sha256_hex(body)
        content_path = await content_store.save_content(project_id, chapter.id, content_hash, "markdown", body)
        revision = await db_ops.create_chapter_revision(
            ChapterRevision(
                chapter_id=chapter.id,
                revision_number=index + 1,
                content_hash=content_hash,
                content_path=content_path,
                content_format="markdown",
                word_count=len(body),
                source_type=RevisionSourceType.MANUAL,
                base_revision_id=base_revision_id,
            )
        )
        chain.append(revision)
        base_revision_id = revision.id
    await _promote_current(db_ops, chapter, chain[-1])
    return chapter, chain


def _span_values(content: str, quote: str, occurrence: int = 0) -> dict:
    start = -1
    cursor = 0
    for _ in range(occurrence + 1):
        start = content.index(quote, cursor)
        cursor = start + 1
    return {
        "quote": quote,
        "quote_hash": sha256_hex(quote),
        "span_start": start,
        "span_end": start + len(quote),
    }


async def _make_span_evidence(db_ops, project_id, chapter, revision, content, quote, occurrence=0):
    return await db_ops.create_novel_evidence(
        NovelEvidence(
            project_id=project_id,
            chapter_id=chapter.id,
            revision_id=revision.id,
            analysis_source=AnalysisSource.HUMAN_MANUAL,
            **_span_values(content, quote, occurrence),
        )
    )


async def _jobs_of_chapter(novel_session, chapter_id):
    result = await novel_session.execute(
        select(NovelKnowledgeInvalidationJob).where(NovelKnowledgeInvalidationJob.chapter_id == chapter_id)
    )
    return list(result.scalars().all())


async def test_save_revision_enqueues_one_job_per_new_revision_and_none_when_unchanged(
    novel_session, project_service, db_ops, content_store
):
    """Revision + job are written together; an identical body creates neither."""
    revision_service = ChapterRevisionService(
        session=novel_session,
        content_store=content_store,
        document_sync_service=_NoopDocumentSync(),
    )
    project = await _make_project(project_service)
    chapter = await _make_chapter(db_ops, project.id)

    first = await revision_service.save_revision(chapter.id, USER, "第一版正文")
    jobs = await _jobs_of_chapter(novel_session, chapter.id)
    assert len(jobs) == 1
    assert jobs[0].target_revision_id == first.id
    assert jobs[0].base_revision_id is None
    assert jobs[0].status == InvalidationJobStatus.PENDING
    assert jobs[0].project_id == project.id

    second = await revision_service.save_revision(chapter.id, USER, "第二版正文", base_revision_id=first.id)
    jobs = await _jobs_of_chapter(novel_session, chapter.id)
    assert len(jobs) == 2
    by_target = {job.target_revision_id: job for job in jobs}
    assert by_target[second.id].base_revision_id == first.id
    assert by_target[second.id].status == InvalidationJobStatus.PENDING

    # Re-saving the current body is not a new version and must not enqueue.
    unchanged = await revision_service.save_revision(chapter.id, USER, "第二版正文", base_revision_id=second.id)
    assert unchanged.id == second.id
    assert len(await _jobs_of_chapter(novel_session, chapter.id)) == 2

    # Rollback always creates a new RESTORE revision, hence its own job.
    restored = await revision_service.rollback_to_revision(chapter.id, USER, first.id)
    assert restored.source_type == RevisionSourceType.RESTORE
    jobs = await _jobs_of_chapter(novel_session, chapter.id)
    assert len(jobs) == 3
    by_target = {job.target_revision_id: job for job in jobs}
    assert by_target[restored.id].base_revision_id == second.id


async def test_job_enqueue_failure_rolls_the_revision_back(
    novel_session, project_service, db_ops, content_store, monkeypatch
):
    """A revision is never durable without its invalidation job."""
    revision_service = ChapterRevisionService(
        session=novel_session,
        content_store=content_store,
        document_sync_service=_NoopDocumentSync(),
    )
    project = await _make_project(project_service)
    chapter = await _make_chapter(db_ops, project.id)
    chapter_id = chapter.id
    first = await revision_service.save_revision(chapter_id, USER, "第一版正文")
    first_id = first.id
    await novel_session.commit()

    async def _boom(*args, **kwargs):
        raise RuntimeError("job insert failed")

    monkeypatch.setattr(novel_repositories, "_add_invalidation_job_row", _boom)
    with pytest.raises(RuntimeError, match="job insert failed"):
        await revision_service.save_revision(chapter_id, USER, "第二版正文", base_revision_id=first_id)

    # In production ``execute_with_transaction`` owns this rollback; here the
    # injected session does, and it must leave nothing of the failed save behind.
    await novel_session.rollback()
    assert await novel_session.scalar(select(func.count(ChapterRevision.id))) == 1
    assert await novel_session.scalar(select(func.count(NovelKnowledgeInvalidationJob.id))) == 1
    stored_chapter = await _fresh(novel_session, NovelChapter, chapter_id)
    assert stored_chapter.current_revision_id == first_id


async def test_execute_uses_the_diff_to_preserve_only_unchanged_spans(
    novel_session, project_service, db_ops, content_store
):
    """Unchanged evidence stays VALID; changed evidence goes STALE (strategy DIFF)."""
    service = NovelKnowledgeInvalidationService(session=novel_session, content_store=content_store)
    project = await _make_project(project_service)

    old_body = "第一行 重复句\n第二行内容\n重复句 收尾"
    new_body = "第一行 重复句\n第二行内容\n改写后的新内容"
    chapter, chain = await _make_body_chain(db_ops, content_store, project.id, [old_body, new_body])

    preserved = await _make_span_evidence(db_ops, project.id, chapter, chain[0], old_body, "重复句", occurrence=0)
    repeated_but_changed = await _make_span_evidence(
        db_ops, project.id, chapter, chain[0], old_body, "重复句", occurrence=1
    )
    removed = await _make_span_evidence(db_ops, project.id, chapter, chain[0], old_body, "收尾")

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    _, execution = await _claim_and_execute(service, job.id)

    assert execution.status == INVALIDATION_EXECUTION_DONE
    assert execution.strategy == InvalidationStrategy.DIFF.value
    assert execution.evidence_preserved == 1
    assert execution.evidence_marked_stale == 2

    assert (await _fresh(novel_session, NovelEvidence, preserved.id)).validity_status == EvidenceValidityStatus.VALID
    for evidence in (repeated_but_changed, removed):
        stored = await _fresh(novel_session, NovelEvidence, evidence.id)
        assert stored.validity_status == EvidenceValidityStatus.STALE
        assert chain[1].id in (stored.stale_reason or "")

    stored_job = await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)
    assert stored_job.status == InvalidationJobStatus.DONE
    assert stored_job.strategy == InvalidationStrategy.DIFF
    assert stored_job.evidence_preserved == 1
    assert stored_job.evidence_marked_stale == 2


async def test_execute_falls_back_to_chapter_scope_for_a_large_rewrite(
    novel_session, project_service, db_ops, content_store
):
    service = NovelKnowledgeInvalidationService(session=novel_session, content_store=content_store)
    project = await _make_project(project_service)

    old_body = "\n".join(f"旧正文第{index}行" for index in range(300))
    new_body = "\n".join(f"新正文第{index}行" for index in range(5))
    chapter, chain = await _make_body_chain(db_ops, content_store, project.id, [old_body, new_body])
    evidence = await _make_span_evidence(db_ops, project.id, chapter, chain[0], old_body, "旧正文第0行")

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    _, execution = await _claim_and_execute(service, job.id)

    assert execution.status == INVALIDATION_EXECUTION_DONE
    assert execution.strategy == InvalidationStrategy.CHAPTER.value
    stored = await _fresh(novel_session, NovelEvidence, evidence.id)
    assert stored.validity_status == EvidenceValidityStatus.STALE


async def test_execute_falls_back_when_the_body_object_is_unavailable(
    novel_session, project_service, db_ops, content_store
):
    """Missing body objects must degrade to the safe chapter scope, never crash."""
    service = NovelKnowledgeInvalidationService(session=novel_session, content_store=content_store)
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    evidence = await _make_revision_evidence(db_ops, project.id, chapter, chain[0], "no-body")

    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )
    _, execution = await _claim_and_execute(service, job.id)

    assert execution.status == INVALIDATION_EXECUTION_DONE
    assert execution.strategy == InvalidationStrategy.CHAPTER.value
    assert (await _fresh(novel_session, NovelEvidence, evidence.id)).validity_status == EvidenceValidityStatus.STALE


async def test_invalidation_keeps_other_chapters_and_other_evidence_valid(
    service, project_service, entity_service, db_ops, novel_session
):
    """One changed chapter must never invalidate another chapter's evidence."""
    project = await _make_project(project_service)
    changed_chapter, changed_chain = await _make_chapter_chain(db_ops, project.id, revisions=2, number=1)
    other_chapter, other_chain = await _make_chapter_chain(db_ops, project.id, revisions=2, number=2)

    changed_evidence = await _make_revision_evidence(db_ops, project.id, changed_chapter, changed_chain[0], "changed")
    other_evidence = await _make_revision_evidence(db_ops, project.id, other_chapter, other_chain[1], "other")
    entity = await _make_entity(entity_service, project.id, "跨章节实体")
    await _link_entity_evidence(db_ops, project.id, entity.id, changed_evidence.id)
    await _link_entity_evidence(db_ops, project.id, entity.id, other_evidence.id)

    job = await service.enqueue_invalidation(
        project.id,
        USER,
        chapter_id=changed_chapter.id,
        target_revision_id=changed_chain[1].id,
        base_revision_id=changed_chain[0].id,
    )
    _, execution = await _claim_and_execute(service, job.id)

    assert execution.status == INVALIDATION_EXECUTION_DONE
    assert (await _fresh(novel_session, NovelEvidence, changed_evidence.id)).validity_status == (
        EvidenceValidityStatus.STALE
    )
    assert (await _fresh(novel_session, NovelEvidence, other_evidence.id)).validity_status == (
        EvidenceValidityStatus.VALID
    )
    # The entity still has a valid basis, so the knowledge is not lost.
    stored_entity = await _fresh(novel_session, NovelEntity, entity.id)
    assert stored_entity.review_status == KnowledgeReviewStatus.CANDIDATE
    assert stored_entity.merged_into_entity_id is None


async def test_run_invalidation_job_task_body_settles_the_addressed_job(
    service, project_service, db_ops, novel_session
):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2, number=1)
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )

    payload = await run_invalidation_job_task_body(novel_session, job.id)
    assert payload["processed"] == 1
    assert payload["executions"][0]["job_id"] == job.id
    assert payload["executions"][0]["status"] == INVALIDATION_EXECUTION_DONE
    assert (await _fresh(novel_session, NovelKnowledgeInvalidationJob, job.id)).status == InvalidationJobStatus.DONE

    # A duplicate delivery cannot re-run a DONE job.
    again = await run_invalidation_job_task_body(novel_session, job.id)
    assert again["processed"] == 0
    assert again["executions"][0]["status"] == "not_claimed"

    # Batch mode drains what is claimable and stops when nothing is left.
    other_chapter, other_chain = await _make_chapter_chain(db_ops, project.id, revisions=2, number=2)
    await service.enqueue_invalidation(
        project.id,
        USER,
        chapter_id=other_chapter.id,
        target_revision_id=other_chain[1].id,
        base_revision_id=other_chain[0].id,
    )
    batch = await run_invalidation_job_task_body(novel_session, max_jobs=5)
    assert batch["processed"] == 1
    assert batch["executions"][0]["job_id"] == (await _jobs_of_chapter(novel_session, other_chapter.id))[0].id


async def test_recover_stale_jobs_redispatch_only_claimable_jobs(
    service, project_service, db_ops, novel_session, monkeypatch
):
    calls = []
    monkeypatch.setattr(invalidation_module, "dispatch_invalidation_job", lambda job_id: calls.append(job_id))
    project = await _make_project(project_service)

    expired_chapter, expired_chain = await _make_chapter_chain(db_ops, project.id, revisions=2, number=1)
    expired = await service.enqueue_invalidation(
        project.id,
        USER,
        chapter_id=expired_chapter.id,
        target_revision_id=expired_chain[1].id,
        base_revision_id=expired_chain[0].id,
    )
    await service.claim_job(expired.id)
    await novel_session.execute(
        update(NovelKnowledgeInvalidationJob)
        .where(NovelKnowledgeInvalidationJob.id == expired.id)
        .values(lease_expires_at=utc_now() - timedelta(minutes=5))
    )

    live_chapter, live_chain = await _make_chapter_chain(db_ops, project.id, revisions=2, number=2)
    live = await service.enqueue_invalidation(
        project.id,
        USER,
        chapter_id=live_chapter.id,
        target_revision_id=live_chain[1].id,
        base_revision_id=live_chain[0].id,
    )
    assert await service.claim_job(live.id) is not None

    done_chapter, done_chain = await _make_chapter_chain(db_ops, project.id, revisions=2, number=3)
    done = await service.enqueue_invalidation(
        project.id,
        USER,
        chapter_id=done_chapter.id,
        target_revision_id=done_chain[1].id,
        base_revision_id=done_chain[0].id,
    )
    await _claim_and_execute(service, done.id)

    pending_chapter, pending_chain = await _make_chapter_chain(db_ops, project.id, revisions=2, number=4)
    pending = await service.enqueue_invalidation(
        project.id,
        USER,
        chapter_id=pending_chapter.id,
        target_revision_id=pending_chain[1].id,
        base_revision_id=pending_chain[0].id,
    )
    await novel_session.execute(
        update(NovelKnowledgeInvalidationJob)
        .where(NovelKnowledgeInvalidationJob.id == pending.id)
        .values(gmt_created=utc_now() - timedelta(hours=1))
    )

    summary = await service.recover_stale_jobs(limit=10)

    assert summary == {"reclaimed": 1, "redispatched": 2, "stale_pending": 1}
    assert set(calls) == {expired.id, pending.id}
    assert (await _fresh(novel_session, NovelKnowledgeInvalidationJob, expired.id)).status == (
        InvalidationJobStatus.PENDING
    )
    assert (await _fresh(novel_session, NovelKnowledgeInvalidationJob, live.id)).status == (
        InvalidationJobStatus.RUNNING
    )
    assert (await _fresh(novel_session, NovelKnowledgeInvalidationJob, done.id)).status == InvalidationJobStatus.DONE
    assert (await _fresh(novel_session, NovelKnowledgeInvalidationJob, pending.id)).status == (
        InvalidationJobStatus.PENDING
    )


async def test_manual_retry_dispatches_the_requeued_job(service, project_service, db_ops, novel_session, monkeypatch):
    calls = []
    monkeypatch.setattr(invalidation_module, "dispatch_invalidation_job", lambda job_id: calls.append(job_id))
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    job = await db_ops.create_invalidation_job(
        NovelKnowledgeInvalidationJob(
            project_id=project.id,
            chapter_id=chapter.id,
            target_revision_id=chain[1].id,
            base_revision_id=chain[0].id,
            status=InvalidationJobStatus.FAILED,
            attempt_count=5,
            last_error="boom",
        )
    )

    retried = await service.retry_failed_job(job.id, USER)

    assert retried.status == InvalidationJobStatus.PENDING
    assert calls == [job.id]


async def test_incremental_extraction_starts_from_the_new_revision(service, project_service, db_ops, novel_session):
    project = await _make_project(project_service)
    chapter, chain = await _make_chapter_chain(db_ops, project.id, revisions=2)
    job = await service.enqueue_invalidation(
        project.id, USER, chapter_id=chapter.id, target_revision_id=chain[1].id, base_revision_id=chain[0].id
    )

    with pytest.raises(NovelInvalidOperationException):
        await service.trigger_incremental_extraction(project.id, job.id, USER)

    await _claim_and_execute(service, job.id)

    first = await service.trigger_incremental_extraction(project.id, job.id, USER)
    assert first.created is True
    assert first.run.chapter_id == chapter.id
    assert first.run.revision_id == chain[1].id
    assert first.run.status == ExtractionRunStatus.PENDING

    # Idempotent: the same revision/config reuses the run instead of re-calling
    # the model, and nothing is auto-confirmed.
    second = await service.trigger_incremental_extraction(project.id, job.id, USER)
    assert second.created is False
    assert second.run.id == first.run.id
