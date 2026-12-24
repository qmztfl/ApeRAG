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

"""Extraction-run management tests (M2.7.2).

Covers the run state machine, the configuration-level idempotency, worker
leasing / fencing / crash recovery, the batch bound and the HTTP surface. The
real service, repositories, models and M2.3 services run against the shared
in-memory SQLite ``novel_session``; only the completion model is a controllable
stand-in and Celery dispatch is replaced by a recording stub.
"""

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from aperag.db.models import Role, User
from aperag.db.ops import AsyncDatabaseOps
from aperag.exception_handlers import register_exception_handlers
from aperag.exceptions import NovelChapterNotFoundException, NovelInvalidOperationException, ValidationException
from aperag.novel.content_store import NovelContentStore
from aperag.novel.diff import count_words, sha256_hex
from aperag.novel.knowledge_models import (
    AnalysisSource,
    EvidenceType,
    ExtractionRunStatus,
    KnowledgeReviewStatus,
    NovelEntity,
    NovelEntityAlias,
    NovelEntityType,
    NovelEvidence,
    NovelKnowledgeExtractionRun,
    NovelRelationship,
)
from aperag.novel.knowledge_segmentation import SegmentationConfig, segment_content
from aperag.novel.models import ChapterRevision, RevisionSourceType
from aperag.objectstore.local import AsyncLocal, LocalConfig
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_entity_service import NovelEntityService
from aperag.service.novel_evidence_service import NovelEvidenceService
from aperag.service.novel_knowledge_extraction_run_service import (
    DEFAULT_PROMPT_VERSION,
    NovelKnowledgeExtractionRunService,
    extraction_idempotency_key,
)
from aperag.service.novel_project_service import NovelProjectService
from aperag.utils.utils import utc_now
from aperag.views.auth import required_user
from aperag.views.novel import get_extraction_run_service
from aperag.views.novel import router as novel_router

USER = "user1"
OTHER_USER = "user2"

BODY = "张三看着李四，沉声道：“从今日起，你便是我的徒弟。”\n李四跪下叩首，称张三为师父，从此二人以师徒相称。"

RUN_LEASE_SECONDS = 30


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #
class FakeCompletion:
    """Controllable completion stand-in (records prompts, optional failure)."""

    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.prompts = []

    async def agenerate(self, history=None, prompt=None, images=None, memory=False):
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        return self.response


def _payload():
    return {
        "entities": [
            {
                "key": "e1",
                "name": "张三",
                "entity_type": "CHARACTER",
                "description": "师父",
                "confidence": 0.9,
                "evidence_keys": ["ev1"],
            },
            {
                "key": "e2",
                "name": "李四",
                "entity_type": "CHARACTER",
                "description": "徒弟",
                "confidence": 0.8,
                "evidence_keys": ["ev1"],
            },
        ],
        "aliases": [
            {
                "key": "a1",
                "entity_key": "e2",
                "alias_text": "四儿",
                "alias_type": "NICKNAME",
                "evidence_keys": ["ev2"],
            }
        ],
        "relationships": [
            {
                "key": "r1",
                "source_entity_key": "e1",
                "target_entity_key": "e2",
                "relationship_type": "师徒",
                "description": "张三收李四为徒",
                "is_directed": True,
                "confidence": 0.9,
                "evidence_keys": ["ev2"],
            }
        ],
        "evidence": [
            {"key": "ev1", "quote": "张三看着李四", "evidence_type": "NARRATION"},
            {"key": "ev2", "quote": "你便是我的徒弟", "evidence_type": "DIALOGUE"},
        ],
    }


def _json(payload=None):
    return json.dumps(payload or _payload(), ensure_ascii=False)


@pytest.fixture
def db_ops(novel_session):
    return AsyncDatabaseOps(novel_session)


@pytest.fixture
def content_store(tmp_path):
    return NovelContentStore(store=AsyncLocal(LocalConfig(root_dir=str(tmp_path))))


@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


@pytest.fixture
def chapter_service(novel_session):
    return NovelChapterService(session=novel_session)


@pytest.fixture(autouse=True)
def dispatched(monkeypatch):
    """Never publish to a broker; record the run ids that would be dispatched."""
    calls = []
    monkeypatch.setattr(
        "aperag.service.novel_knowledge_extraction_run_service._dispatch_extraction_run",
        lambda run_id: calls.append(run_id),
    )
    return calls


def _service(novel_session, content_store, completion=None, *, lease_seconds=RUN_LEASE_SECONDS, heartbeat=120.0):
    return NovelKnowledgeExtractionRunService(
        session=novel_session,
        content_store=content_store,
        completion_service=completion,
        lease_seconds=lease_seconds,
        lease_heartbeat_seconds=heartbeat,
    )


async def _make_project(project_service, title="Novel", settings=None):
    return await project_service.create_project(user_id=USER, title=title, settings=settings)


async def _make_chapter(chapter_service, project_id, title="第一章"):
    return await chapter_service.create_chapter(project_id, USER, title=title)


async def _make_revision(db_ops, content_store, chapter, content=BODY, *, number=1):
    content_hash = sha256_hex(content)
    content_path = await content_store.save_content(chapter.project_id, chapter.id, content_hash, "markdown", content)
    revision = await db_ops.create_chapter_revision(
        ChapterRevision(
            chapter_id=chapter.id,
            revision_number=number,
            content_hash=content_hash,
            content_path=content_path,
            content_format="markdown",
            word_count=count_words(content),
            source_type=RevisionSourceType.MANUAL,
            created_by=USER,
        )
    )
    await db_ops.update_novel_chapter(chapter.id, chapter.project_id, {"current_revision_id": revision.id})
    return revision


async def _setup_chapter(db_ops, content_store, project_service, chapter_service, content=BODY, *, settings=None):
    project = await _make_project(project_service, settings=settings)
    chapter = await _make_chapter(chapter_service, project.id)
    revision = await _make_revision(db_ops, content_store, chapter, content)
    return project, chapter, revision


async def _count(session, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))


async def _refresh(session, model, row_id):
    result = await session.execute(select(model).where(model.id == row_id).execution_options(populate_existing=True))
    return result.scalars().one()


# --------------------------------------------------------------------------- #
# 1. Idempotency of one configuration
# --------------------------------------------------------------------------- #
async def test_same_configuration_reuses_one_run(
    novel_session, db_ops, content_store, project_service, chapter_service, dispatched
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()))

    first = await service.request_chapter_extraction(project.id, chapter.id, USER)
    second = await service.request_chapter_extraction(project.id, chapter.id, USER)

    assert first.created is True
    assert second.created is False
    assert first.run.id == second.run.id
    assert first.run.revision_id == revision.id
    assert first.run.prompt_version == DEFAULT_PROMPT_VERSION
    assert first.run.status == ExtractionRunStatus.PENDING
    assert first.run.idempotency_key == extraction_idempotency_key(
        project.id, chapter.id, revision.id, DEFAULT_PROMPT_VERSION
    )
    assert await _count(novel_session, NovelKnowledgeExtractionRun) == 1
    # Only the creating request dispatches; a repeat never double-publishes.
    assert dispatched == [first.run.id]


async def test_different_prompt_version_starts_a_new_run(
    novel_session, db_ops, content_store, project_service, chapter_service, dispatched
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    completion = FakeCompletion(_json())
    service = _service(novel_session, content_store, completion)

    first = await service.request_chapter_extraction(project.id, chapter.id, USER, prompt_version="v1")
    payload = await service.execute_run(first.run.id)
    assert payload["status"] == "completed"
    assert (await _refresh(novel_session, NovelKnowledgeExtractionRun, first.run.id)).status == (
        ExtractionRunStatus.SUCCEEDED
    )

    second = await service.request_chapter_extraction(project.id, chapter.id, USER, prompt_version="v2")

    assert second.created is True
    assert second.run.id != first.run.id
    assert second.run.revision_id == revision.id
    assert await _count(novel_session, NovelKnowledgeExtractionRun) == 2
    assert dispatched == [first.run.id, second.run.id]
    assert len(completion.prompts) == 1


async def test_different_configuration_is_rejected_while_a_run_is_active(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()))

    first = await service.request_chapter_extraction(project.id, chapter.id, USER, prompt_version="v1")
    await db_ops.claim_extraction_run(first.run.id, lease_seconds=RUN_LEASE_SECONDS)

    with pytest.raises(NovelInvalidOperationException) as exc:
        await service.request_chapter_extraction(project.id, chapter.id, USER, prompt_version="v2")
    assert exc.value.details["reason"] == "run_in_progress"
    assert exc.value.details["active_run_id"] == first.run.id

    assert await _count(novel_session, NovelKnowledgeExtractionRun) == 1


async def test_queued_run_of_another_configuration_is_cancelled_not_blocking(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()))

    first = await service.request_chapter_extraction(project.id, chapter.id, USER, prompt_version="v1")
    second = await service.request_chapter_extraction(project.id, chapter.id, USER, prompt_version="v2")

    cancelled = await _refresh(novel_session, NovelKnowledgeExtractionRun, first.run.id)
    assert cancelled.status == ExtractionRunStatus.CANCELLED
    assert cancelled.error_code == "superseded"
    assert second.created is True
    assert second.run.status == ExtractionRunStatus.PENDING


# --------------------------------------------------------------------------- #
# 2. Claim ownership
# --------------------------------------------------------------------------- #
async def test_concurrent_claim_has_exactly_one_winner(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()))
    run = (await service.request_chapter_extraction(project.id, chapter.id, USER)).run

    first = await db_ops.claim_extraction_run(run.id, lease_seconds=RUN_LEASE_SECONDS)
    second = await db_ops.claim_extraction_run(run.id, lease_seconds=RUN_LEASE_SECONDS)

    assert first is not None
    assert first.status == ExtractionRunStatus.RUNNING
    assert first.attempt == 1
    assert first.lease_owner
    assert second is None

    # Duplicate Celery delivery is a no-op instead of a second model call.
    assert await service.execute_run(run.id) == {"run_id": run.id, "status": "not_claimed"}


# --------------------------------------------------------------------------- #
# 3. Crash recovery and fencing
# --------------------------------------------------------------------------- #
async def test_expired_lease_is_reclaimed_and_stale_worker_is_fenced_out(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()))
    run = (await service.request_chapter_extraction(project.id, chapter.id, USER)).run

    stale = await db_ops.claim_extraction_run(run.id, lease_seconds=RUN_LEASE_SECONDS)
    # Capture the fencing token before any other statement refreshes the row.
    stale_token = stale.lease_owner
    later = utc_now() + timedelta(seconds=RUN_LEASE_SECONDS + 30)
    reclaimed = await db_ops.reclaim_expired_extraction_runs(now=later)

    assert [item.id for item in reclaimed] == [run.id]
    assert reclaimed[0].status == ExtractionRunStatus.PENDING
    assert reclaimed[0].lease_owner is None

    fresh = await db_ops.claim_extraction_run(run.id, lease_seconds=RUN_LEASE_SECONDS)
    assert fresh is not None and fresh.lease_owner != stale_token

    stale_result = await db_ops.finalize_extraction_run_atomic(
        run.id, stale_token, result_counts={"status": "completed"}
    )
    assert stale_result.status == "lease_lost"
    assert await _count(novel_session, NovelEntity) == 0

    fresh_result = await db_ops.finalize_extraction_run_atomic(
        run.id, fresh.lease_owner, result_counts={"status": "completed"}
    )
    assert fresh_result.status == "succeeded"
    assert (await _refresh(novel_session, NovelKnowledgeExtractionRun, run.id)).status == (
        ExtractionRunStatus.SUCCEEDED
    )
    assert await _count(novel_session, NovelEntity) == 0


async def test_attempt_budget_exhaustion_fails_the_run(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()))
    run = (await service.request_chapter_extraction(project.id, chapter.id, USER)).run

    for _ in range(run.max_attempts):
        claimed = await db_ops.claim_extraction_run(run.id, lease_seconds=RUN_LEASE_SECONDS)
        assert claimed is not None
        later = utc_now() + timedelta(seconds=RUN_LEASE_SECONDS + 30)
        await db_ops.reclaim_expired_extraction_runs(now=later)

    exhausted = await _refresh(novel_session, NovelKnowledgeExtractionRun, run.id)
    assert exhausted.status == ExtractionRunStatus.FAILED
    assert exhausted.error_code == "lease_expired"
    assert await db_ops.claim_extraction_run(run.id, lease_seconds=RUN_LEASE_SECONDS) is None


async def test_recovery_scan_redispatches_only_claimable_runs(
    novel_session, db_ops, content_store, project_service, chapter_service, dispatched
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()))
    run = (await service.request_chapter_extraction(project.id, chapter.id, USER)).run
    dispatched.clear()

    # A live lease is never re-dispatched.
    await db_ops.claim_extraction_run(run.id, lease_seconds=RUN_LEASE_SECONDS)
    summary = await service.recover_stale_runs()
    assert summary["redispatched"] == 0
    assert dispatched == []

    # After expiry the run is reclaimed and re-published once.
    summary = await service.recover_stale_runs(now=utc_now() + timedelta(seconds=RUN_LEASE_SECONDS + 30))
    assert summary["reclaimed"] == 1
    assert summary["redispatched"] == 1
    assert dispatched == [run.id]


# --------------------------------------------------------------------------- #
# 4. Successful / failed execution
# --------------------------------------------------------------------------- #
async def test_succeeded_run_is_never_sent_to_the_model_twice(
    novel_session, db_ops, content_store, project_service, chapter_service, dispatched
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    completion = FakeCompletion(_json())
    service = _service(novel_session, content_store, completion)

    created = await service.request_chapter_extraction(project.id, chapter.id, USER)
    payload = await service.execute_run(created.run.id)
    assert payload["status"] == "completed"
    assert payload["counts"]["entities_created"] == 2
    assert payload["counts"]["segmentation"]["mode"] == "chapter"
    assert payload["counts"]["prompt"]["template"] == "v2-chapter"
    assert len(completion.prompts) == 1
    assert await _count(novel_session, NovelEntity) == 2
    assert await _count(novel_session, NovelEvidence) == 2

    repeated = await service.request_chapter_extraction(project.id, chapter.id, USER)
    assert repeated.created is False
    assert repeated.run.id == created.run.id
    assert repeated.run.status == ExtractionRunStatus.SUCCEEDED

    # A duplicate delivery is a no-op as well.
    assert (await service.execute_run(created.run.id))["skipped"] == "already_succeeded"
    assert len(completion.prompts) == 1
    assert dispatched == [created.run.id]


async def test_failed_run_retry_does_not_duplicate_knowledge(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    failing = _service(novel_session, content_store, FakeCompletion(error=RuntimeError("provider down")))
    run = (await failing.request_chapter_extraction(project.id, chapter.id, USER)).run

    payload = await failing.execute_run(run.id)
    assert payload["status"] == "failed"
    assert payload["error_code"] == "llm_call_failed"
    failed_run = await _refresh(novel_session, NovelKnowledgeExtractionRun, run.id)
    assert failed_run.status == ExtractionRunStatus.FAILED
    assert failed_run.finished_at is not None
    assert await _count(novel_session, NovelEntity) == 0

    working = _service(novel_session, content_store, FakeCompletion(_json()))
    retried = await working.request_chapter_extraction(project.id, chapter.id, USER)
    assert retried.created is False
    assert retried.run.id == run.id
    assert retried.run.status == ExtractionRunStatus.PENDING
    assert retried.run.attempt == 0

    assert (await working.execute_run(run.id))["status"] == "completed"
    counts = {
        model.__name__: await _count(novel_session, model)
        for model in (NovelEntity, NovelEntityAlias, NovelRelationship, NovelEvidence)
    }

    # Re-running the same configuration after success changes nothing.
    again = await working.request_chapter_extraction(project.id, chapter.id, USER)
    assert again.run.status == ExtractionRunStatus.SUCCEEDED
    assert (await working.execute_run(run.id))["skipped"] == "already_succeeded"
    assert counts == {
        model.__name__: await _count(novel_session, model)
        for model in (NovelEntity, NovelEntityAlias, NovelRelationship, NovelEvidence)
    }


async def test_empty_body_run_succeeds_without_calling_the_model(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(
        db_ops, content_store, project_service, chapter_service, content="   \n\t "
    )
    completion = FakeCompletion(_json())
    service = _service(novel_session, content_store, completion)

    created = await service.request_chapter_extraction(project.id, chapter.id, USER)
    payload = await service.execute_run(created.run.id)

    assert payload["status"] == "empty"
    assert completion.prompts == []
    finished = await _refresh(novel_session, NovelKnowledgeExtractionRun, created.run.id)
    assert finished.status == ExtractionRunStatus.SUCCEEDED
    assert finished.result_counts == {"status": "empty"}
    assert await _count(novel_session, NovelEvidence) == 0


# --------------------------------------------------------------------------- #
# 5. Batch extraction
# --------------------------------------------------------------------------- #
async def _make_chapters_with_body(db_ops, content_store, chapter_service, project_id, count):
    chapters = []
    for index in range(count):
        chapter = await _make_chapter(chapter_service, project_id, title=f"Chapter {index + 1}")
        await _make_revision(db_ops, content_store, chapter, BODY, number=1)
        chapters.append(chapter)
    return chapters


async def test_batch_extraction_is_bounded_and_skips_succeeded_chapters(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project = await _make_project(project_service)
    await _make_chapters_with_body(db_ops, content_store, chapter_service, project.id, 3)
    service = _service(novel_session, content_store, FakeCompletion(_json()))

    first = await service.request_project_extraction(project.id, USER, limit=2)
    assert first.requested == 2
    assert first.created == 2
    assert first.limited is True
    assert len(first.runs) == 2
    assert await _count(novel_session, NovelKnowledgeExtractionRun) == 2

    # The same batch again reuses the queued runs instead of creating more work.
    second = await service.request_project_extraction(project.id, USER, limit=2)
    assert second.created == 0
    assert second.reused == 2
    assert await _count(novel_session, NovelKnowledgeExtractionRun) == 2

    for run in first.runs:
        assert (await service.execute_run(run.id))["status"] == "completed"

    third = await service.request_project_extraction(project.id, USER, limit=2)
    assert third.runs == []
    assert [skip.reason for skip in third.skipped] == ["already_succeeded", "already_succeeded"]


async def test_batch_limit_is_validated(novel_session, db_ops, content_store, project_service, chapter_service):
    project = await _make_project(project_service)
    chapters = await _make_chapters_with_body(db_ops, content_store, chapter_service, project.id, 2)
    service = _service(novel_session, content_store, FakeCompletion(_json()))

    with pytest.raises(ValidationException):
        await service.request_project_extraction(project.id, USER, limit=0)
    with pytest.raises(ValidationException):
        await service.request_project_extraction(project.id, USER, limit=10_000)
    with pytest.raises(ValidationException):
        await service.request_project_extraction(project.id, USER, chapter_ids=[c.id for c in chapters], limit=1)

    other_project = await _make_project(project_service, title="Other")
    foreign = (await _make_chapters_with_body(db_ops, content_store, chapter_service, other_project.id, 1))[0]
    with pytest.raises(NovelChapterNotFoundException):
        await service.request_project_extraction(project.id, USER, chapter_ids=[foreign.id])

    assert await _count(novel_session, NovelKnowledgeExtractionRun) == 0


async def test_batch_without_body_chapters_is_skipped(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project = await _make_project(project_service)
    await _make_chapter(chapter_service, project.id, title="Empty chapter")
    service = _service(novel_session, content_store, FakeCompletion(_json()))

    result = await service.request_project_extraction(project.id, USER)

    assert result.requested == 0
    assert result.runs == []
    assert await _count(novel_session, NovelKnowledgeExtractionRun) == 0


# --------------------------------------------------------------------------- #
# 6. API surface
# --------------------------------------------------------------------------- #
def _user(user_id: str) -> User:
    return User(
        id=user_id,
        username=user_id,
        email=f"{user_id}@example.com",
        hashed_password="not-a-real-hash",
        role=Role.RO,
        is_active=True,
    )


@pytest.fixture
def app(novel_session, content_store):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[required_user] = lambda: _user(USER)
    application.dependency_overrides[get_extraction_run_service] = lambda: _service(
        novel_session, content_store, FakeCompletion(_json())
    )
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def test_extraction_run_api_flow(
    app, client, novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)

    response = await client.post(
        f"/api/v1/novel/projects/{project.id}/chapters/{chapter.id}/knowledge/extract", json={}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] is True
    assert body["run"]["status"] == "PENDING"
    assert body["run"]["revision_id"] == revision.id
    run_id = body["run"]["id"]

    listed = await client.get(f"/api/v1/novel/projects/{project.id}/knowledge/runs")
    assert listed.status_code == 200, listed.text
    payload = listed.json()
    assert payload["total"] == 1
    assert payload["items"][0]["id"] == run_id
    assert payload["items"][0]["model_snapshot"] is None
    assert "lease_owner" not in payload["items"][0]

    detail = await client.get(f"/api/v1/novel/projects/{project.id}/knowledge/runs/{run_id}")
    assert detail.status_code == 200
    assert detail.json()["id"] == run_id

    missing = await client.get(f"/api/v1/novel/projects/{project.id}/knowledge/runs/nker-missing")
    assert missing.status_code == 404
    assert missing.json()["error_code"] == "NOVEL_EXTRACTION_RUN_NOT_FOUND"

    # Another user cannot see the project's runs.
    app.dependency_overrides[required_user] = lambda: _user(OTHER_USER)
    forbidden = await client.get(f"/api/v1/novel/projects/{project.id}/knowledge/runs")
    assert forbidden.status_code == 404

    # The batch endpoint accepts an explicit chapter range.
    app.dependency_overrides[required_user] = lambda: _user(USER)
    batch = await client.post(
        f"/api/v1/novel/projects/{project.id}/knowledge/extract",
        json={"chapter_ids": [chapter.id], "limit": 5},
    )
    assert batch.status_code == 200, batch.text
    assert batch.json()["requested"] == 1
    assert batch.json()["created"] == 0  # the queued run is reused


# --------------------------------------------------------------------------- #
# 7. Long-chapter segmentation, offsets and dedupe (M2.7.3)
# --------------------------------------------------------------------------- #
SEGMENT_SETTINGS = {
    "knowledge_segment_threshold_chars": 1000,
    "knowledge_segment_max_chars": 500,
    "knowledge_segment_overlap_chars": 100,
}
SEGMENT_MARKER = "重叠标记句"


def _long_body():
    """Long body whose marker sits inside the first two segments' overlap.

    Every block is exactly 160 characters joined by blank lines, so paragraph
    boundaries fall at 160, 322, 484, ... With ``max_chars=500`` the first
    window ends at 486 and the second segment starts at 386; the marker at 424
    is therefore quoted by both segments.
    """
    blocks = [
        "甲" * 160,
        "乙" * 160,
        "丁" * 100 + SEGMENT_MARKER + "戊" * (160 - 100 - len(SEGMENT_MARKER)),
        "己" * 160,
        "庚" * 160,
        "辛" * 160,
        "壬" * 160,
        "癸" * 160,
    ]
    return "\n\n".join(blocks)


class MarkerCompletion:
    """Quotes ``marker`` whenever it occurs in the prompt; records every prompt."""

    def __init__(self, marker=SEGMENT_MARKER, error_on_call=None, delay=0.0):
        self.marker = marker
        self.error_on_call = error_on_call
        self.delay = delay
        self.prompts = []

    async def agenerate(self, history=None, prompt=None, images=None, memory=False):
        self.prompts.append(prompt)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error_on_call is not None and len(self.prompts) == self.error_on_call:
            raise RuntimeError("segment model failure")
        if self.marker not in prompt:
            return json.dumps({"entities": [], "aliases": [], "relationships": [], "evidence": []})
        return json.dumps(
            {
                "entities": [
                    {
                        "key": "e1",
                        "name": "张三",
                        "entity_type": "CHARACTER",
                        "description": "师父",
                        "evidence_keys": ["ev1"],
                    }
                ],
                "aliases": [],
                "relationships": [],
                "evidence": [{"key": "ev1", "quote": self.marker, "evidence_type": "NARRATION"}],
            },
            ensure_ascii=False,
        )


def _empty_payload():
    return json.dumps({"entities": [], "aliases": [], "relationships": [], "evidence": []})


async def test_long_chapter_is_segmented_and_evidence_maps_to_the_chapter(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    content = _long_body()
    project, chapter, revision = await _setup_chapter(
        db_ops, content_store, project_service, chapter_service, content, settings=SEGMENT_SETTINGS
    )
    completion = MarkerCompletion()
    service = _service(novel_session, content_store, completion)
    expected = segment_content(content, SegmentationConfig.from_settings(SEGMENT_SETTINGS))
    assert len(expected) > 1

    created = await service.request_chapter_extraction(project.id, chapter.id, USER)
    payload = await service.execute_run(created.run.id)

    assert payload["status"] == "completed"
    assert len(completion.prompts) == len(expected)
    assert all("【分段说明】" in prompt for prompt in completion.prompts)

    run = await _refresh(novel_session, NovelKnowledgeExtractionRun, created.run.id)
    assert run.status == ExtractionRunStatus.SUCCEEDED
    counts = run.result_counts
    assert counts["segmentation"]["mode"] == "segment"
    assert counts["segmentation"]["count"] == len(expected)
    assert counts["segmentation"]["completed"] == len(expected)
    assert counts["prompt"]["template"] == "v2-segment"

    evidence = (await novel_session.execute(select(NovelEvidence))).scalars().all()
    assert len(evidence) == 1
    item = evidence[0]
    assert item.revision_id == revision.id
    assert item.quote == SEGMENT_MARKER
    # The persisted span addresses the original chapter, not the segment.
    assert content[item.span_start : item.span_end] == SEGMENT_MARKER
    # The overlap produced the same quote twice; the natural key collapsed it.
    assert counts["evidence_created"] == 1
    assert counts["evidence_reused"] >= 1
    assert await _count(novel_session, NovelEntity) == 1
    assert counts["entities_created"] == 1
    assert counts["entities_reused"] >= 1


async def test_segment_failure_fails_the_run_without_partial_writes_and_retry_is_idempotent(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    content = _long_body()
    project, chapter, _revision = await _setup_chapter(
        db_ops, content_store, project_service, chapter_service, content, settings=SEGMENT_SETTINGS
    )
    failing = _service(novel_session, content_store, MarkerCompletion(error_on_call=2))
    created = await failing.request_chapter_extraction(project.id, chapter.id, USER)

    payload = await failing.execute_run(created.run.id)

    assert payload["status"] == "failed"
    assert payload["error_code"] == "llm_call_failed"
    assert payload["segment_index"] == 1
    failed_run = await _refresh(novel_session, NovelKnowledgeExtractionRun, created.run.id)
    assert failed_run.status == ExtractionRunStatus.FAILED
    # Segment 1's evidence exists nowhere: the whole run is all-or-nothing.
    assert await _count(novel_session, NovelEvidence) == 0
    assert await _count(novel_session, NovelEntity) == 0

    working = _service(novel_session, content_store, MarkerCompletion())
    retried = await working.request_chapter_extraction(project.id, chapter.id, USER)
    assert retried.created is False
    assert retried.run.id == created.run.id
    assert retried.run.status == ExtractionRunStatus.PENDING

    assert (await working.execute_run(created.run.id))["status"] == "completed"
    assert await _count(novel_session, NovelEvidence) == 1
    assert await _count(novel_session, NovelEntity) == 1


async def test_segmentation_settings_change_the_idempotency_key(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()))

    first = await service.request_chapter_extraction(project.id, chapter.id, USER)
    assert await db_ops.update_novel_project(
        project.id, USER, {"settings": {"knowledge_segment_threshold_chars": 5000}}
    )
    second = await service.request_chapter_extraction(project.id, chapter.id, USER)

    assert second.created is True
    assert second.run.id != first.run.id
    assert second.run.idempotency_key != first.run.idempotency_key
    superseded = await _refresh(novel_session, NovelKnowledgeExtractionRun, first.run.id)
    assert superseded.status == ExtractionRunStatus.CANCELLED


# --------------------------------------------------------------------------- #
# 8. Cross-chapter confirmed context (M2.7.3)
# --------------------------------------------------------------------------- #
async def _create_entity_with_evidence(
    novel_session, project_id, chapter_id, revision_id, content, name, review_status
):
    entity_service = NovelEntityService(session=novel_session)
    evidence_service = NovelEvidenceService(session=novel_session)
    entity = await entity_service.create_entity(
        project_id,
        USER,
        entity_type=NovelEntityType.CHARACTER,
        name=name,
        analysis_source=AnalysisSource.AI_EXTRACTED,
        review_status=review_status,
    )
    quote = "张三看着李四"
    start = content.find(quote)
    evidence = await evidence_service.create_evidence(
        project_id,
        USER,
        evidence_type=EvidenceType.NARRATION,
        analysis_source=AnalysisSource.AI_EXTRACTED,
        chapter_id=chapter_id,
        revision_id=revision_id,
        quote=quote,
        span_start=start,
        span_end=start + len(quote),
    )
    await evidence_service.link_entity_evidence(project_id, USER, entity_id=entity.id, evidence_id=evidence.id)
    entity.has_current_evidence = True
    await novel_session.flush()
    return entity


async def _second_chapter(db_ops, content_store, chapter_service, project_id, content):
    chapter = await _make_chapter(chapter_service, project_id, title="第二章")
    await _make_revision(db_ops, content_store, chapter, content)
    return chapter


async def test_only_confirmed_knowledge_enters_the_prompt(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    confirmed = await _create_entity_with_evidence(
        novel_session, project.id, chapter.id, revision.id, BODY, "张三", KnowledgeReviewStatus.CONFIRMED
    )
    candidate = await _create_entity_with_evidence(
        novel_session, project.id, chapter.id, revision.id, BODY, "李四", KnowledgeReviewStatus.CANDIDATE
    )
    rejected = await _create_entity_with_evidence(
        novel_session, project.id, chapter.id, revision.id, BODY, "王五", KnowledgeReviewStatus.REJECTED
    )

    second = await _second_chapter(
        db_ops, content_store, chapter_service, project.id, "张三又遇见了李四，也想起了王五。"
    )
    completion = FakeCompletion(_empty_payload())
    service = _service(novel_session, content_store, completion)
    created = await service.request_chapter_extraction(project.id, second.id, USER)

    payload = await service.execute_run(created.run.id)

    assert payload["status"] == "completed"
    prompt = completion.prompts[0]
    assert f"实体ID={confirmed.id}" in prompt
    assert candidate.id not in prompt
    assert rejected.id not in prompt
    run = await _refresh(novel_session, NovelKnowledgeExtractionRun, created.run.id)
    assert run.result_counts["context"]["entities"] == 1
    assert run.result_counts["context"]["mode"] == "confirmed"


def _bound_payload(entity_id):
    return json.dumps(
        {
            "entities": [
                {
                    "key": "e1",
                    "name": "张三",
                    "entity_type": "CHARACTER",
                    "existing_entity_id": entity_id,
                    "evidence_keys": ["ev1"],
                }
            ],
            "aliases": [],
            "relationships": [],
            "evidence": [{"key": "ev1", "quote": "张三看着李四", "evidence_type": "NARRATION"}],
        },
        ensure_ascii=False,
    )


async def test_confirmed_entity_binding_reuses_the_entity_instead_of_creating_a_candidate(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    confirmed = await _create_entity_with_evidence(
        novel_session, project.id, chapter.id, revision.id, BODY, "张三", KnowledgeReviewStatus.CONFIRMED
    )
    second = await _second_chapter(db_ops, content_store, chapter_service, project.id, BODY)
    service = _service(novel_session, content_store, FakeCompletion(_bound_payload(confirmed.id)))

    created = await service.request_chapter_extraction(project.id, second.id, USER)
    payload = await service.execute_run(created.run.id)

    assert payload["status"] == "completed"
    counts = payload["counts"]
    assert counts["entities_created"] == 0
    assert counts["entities_reused"] == 1
    assert await _count(novel_session, NovelEntity) == 1
    refreshed = await _refresh(novel_session, NovelEntity, confirmed.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CONFIRMED


async def test_unknown_context_entity_id_fails_the_run(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    await _create_entity_with_evidence(
        novel_session, project.id, chapter.id, revision.id, BODY, "张三", KnowledgeReviewStatus.CONFIRMED
    )
    second = await _second_chapter(db_ops, content_store, chapter_service, project.id, BODY)
    service = _service(novel_session, content_store, FakeCompletion(_bound_payload("ne_ghost")))

    created = await service.request_chapter_extraction(project.id, second.id, USER)
    payload = await service.execute_run(created.run.id)

    assert payload["status"] == "failed"
    assert payload["error_code"] == "invalid_llm_output"
    assert await _count(novel_session, NovelEntity) == 1
    assert await _count(novel_session, NovelEvidence) == 1


# --------------------------------------------------------------------------- #
# 9. Lease renewal and fencing (M2.7.3)
# --------------------------------------------------------------------------- #
async def test_lease_renewal_only_works_for_the_live_holder(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()))
    run = (await service.request_chapter_extraction(project.id, chapter.id, USER)).run
    claimed = await db_ops.claim_extraction_run(run.id, lease_seconds=RUN_LEASE_SECONDS)
    token = claimed.lease_owner
    initial_expiry = claimed.lease_expires_at

    assert await db_ops.renew_extraction_run_lease(run.id, "another-worker", lease_seconds=600) is None

    renewed = await db_ops.renew_extraction_run_lease(run.id, token, lease_seconds=600)
    assert renewed is not None
    assert renewed.lease_expires_at > initial_expiry

    later = utc_now() + timedelta(seconds=601)
    assert await db_ops.renew_extraction_run_lease(run.id, token, lease_seconds=600, now=later) is None

    reclaimed = await db_ops.reclaim_expired_extraction_runs(now=later)
    assert [item.id for item in reclaimed] == [run.id]
    assert reclaimed[0].status == ExtractionRunStatus.PENDING
    # A renewed run is never reclaimed while its lease is live.
    refreshed = await db_ops.claim_extraction_run(run.id, lease_seconds=RUN_LEASE_SECONDS)
    assert refreshed is not None
    live = await db_ops.reclaim_expired_extraction_runs(now=utc_now())
    assert live == []


async def test_heartbeat_renews_the_lease_and_stops_after_loss(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, _revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json()), lease_seconds=1, heartbeat=0.1)
    run = (await service.request_chapter_extraction(project.id, chapter.id, USER)).run
    claimed = await db_ops.claim_extraction_run(run.id, lease_seconds=1)
    token = claimed.lease_owner
    initial_expiry = claimed.lease_expires_at

    stop = asyncio.Event()
    lost = []
    heartbeat = asyncio.create_task(service._lease_heartbeat(run.id, token, stop, lost))
    await asyncio.sleep(0.35)
    stop.set()
    await heartbeat

    assert lost == []
    refreshed = await _refresh(novel_session, NovelKnowledgeExtractionRun, run.id)
    assert refreshed.status == ExtractionRunStatus.RUNNING
    assert refreshed.lease_expires_at > initial_expiry

    # Once Beat reclaimed the run, the old worker's heartbeat reports the loss.
    await db_ops.reclaim_expired_extraction_runs(now=utc_now() + timedelta(seconds=120))
    stop = asyncio.Event()
    lost = []
    heartbeat = asyncio.create_task(service._lease_heartbeat(run.id, token, stop, lost))
    await asyncio.sleep(0.25)
    stop.set()
    await heartbeat
    assert lost == [True]
