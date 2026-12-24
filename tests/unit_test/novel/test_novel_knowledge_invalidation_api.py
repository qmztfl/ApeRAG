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

"""API tests for the knowledge invalidation job surface (M2.7.5a).

The endpoints are a thin, project-scoped and read-mostly layer over the
invalidation service; the risky behaviours covered here are:

- the list is project scoped, paginated, filterable and never exposes the worker
  lease token (the fencing token of a job);
- detail / retry of another project's job looks missing;
- only a ``FAILED`` job can be retried (``DONE`` / ``RUNNING`` are rejected) and a
  retry reuses the same row;
- the incremental extraction trigger only accepts a ``DONE`` job and creates the
  extraction run for the job's target revision.
"""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from aperag.db.models import Role, User
from aperag.db.ops import AsyncDatabaseOps
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.knowledge_models import InvalidationJobStatus, NovelKnowledgeInvalidationJob
from aperag.novel.models import ChapterRevision, NovelChapter, RevisionSourceType
from aperag.service.novel_knowledge_invalidation_service import NovelKnowledgeInvalidationService
from aperag.service.novel_project_service import NovelProjectService
from aperag.views.auth import required_user
from aperag.views.novel import get_invalidation_service
from aperag.views.novel import router as novel_router

USER = "user1"
OTHER_USER = "user2"

JOBS = "/api/v1/novel/projects/{project_id}/knowledge/invalidation-jobs"
JOB = "/api/v1/novel/projects/{project_id}/knowledge/invalidation-jobs/{job_id}"
RETRY = "/api/v1/novel/projects/{project_id}/knowledge/invalidation-jobs/{job_id}/retry"
EXTRACT = "/api/v1/novel/projects/{project_id}/knowledge/invalidation-jobs/{job_id}/extract"


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def service(novel_session):
    return NovelKnowledgeInvalidationService(session=novel_session)


@pytest.fixture
def app(novel_session, service):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[get_invalidation_service] = lambda: service
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


def _user(user_id: str) -> User:
    return User(
        id=user_id,
        username=user_id,
        email=f"{user_id}@example.com",
        hashed_password="not-a-real-hash",
        role=Role.RO,
        is_active=True,
    )


def _login(app: FastAPI, user_id: str = USER) -> None:
    app.dependency_overrides[required_user] = lambda: _user(user_id)


@pytest.fixture
def db_ops(novel_session):
    return AsyncDatabaseOps(novel_session)


@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


async def _make_project(project_service, user_id=USER, title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_chapter(db_ops, project_id, number=1):
    return await db_ops.create_novel_chapter(
        NovelChapter(project_id=project_id, chapter_number=number, title=f"Chapter {number}")
    )


async def _make_revisions(db_ops, chapter_id, count=2):
    chain = []
    base_revision_id = None
    for index in range(count):
        revision = await db_ops.create_chapter_revision(
            ChapterRevision(
                chapter_id=chapter_id,
                revision_number=index + 1,
                content_hash=f"hash-{chapter_id}-{index}",
                content_format="markdown",
                word_count=10,
                source_type=RevisionSourceType.MANUAL,
                base_revision_id=base_revision_id,
            )
        )
        chain.append(revision)
        base_revision_id = revision.id
    return chain


async def _make_job(db_ops, project_id, chapter_id, target_revision_id, base_revision_id, status, **values):
    return await db_ops.create_invalidation_job(
        NovelKnowledgeInvalidationJob(
            project_id=project_id,
            chapter_id=chapter_id,
            target_revision_id=target_revision_id,
            base_revision_id=base_revision_id,
            status=status,
            **values,
        )
    )


async def _fixture_jobs(db_ops, project_service):
    """Three jobs of one project (PENDING / DONE / FAILED) plus one of another."""
    project = await _make_project(project_service, title="Main")
    other_project = await _make_project(project_service, title="Other")

    chapters = []
    jobs = []
    for index, status in enumerate(
        [InvalidationJobStatus.PENDING, InvalidationJobStatus.DONE, InvalidationJobStatus.FAILED], start=1
    ):
        chapter = await _make_chapter(db_ops, project.id, number=index)
        chain = await _make_revisions(db_ops, chapter.id)
        job = await _make_job(db_ops, project.id, chapter.id, chain[1].id, chain[0].id, status)
        chapters.append(chapter)
        jobs.append(job)

    other_chapter = await _make_chapter(db_ops, other_project.id, number=1)
    other_chain = await _make_revisions(db_ops, other_chapter.id)
    other_job = await _make_job(
        db_ops,
        other_project.id,
        other_chapter.id,
        other_chain[1].id,
        other_chain[0].id,
        InvalidationJobStatus.PENDING,
    )
    return project, other_project, chapters, jobs, other_job


# --------------------------------------------------------------------------- #
# Listing / detail
# --------------------------------------------------------------------------- #
async def test_job_list_is_project_scoped_paginated_and_hides_the_lease(app, client, db_ops, project_service):
    project, _, chapters, jobs, _ = await _fixture_jobs(db_ops, project_service)
    _login(app)

    response = await client.get(JOBS.format(project_id=project.id))

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert {item["id"] for item in body["items"]} == {job.id for job in jobs}
    assert body["page"] == 1 and body["page_size"] == 20
    assert body["total_pages"] == 1 and body["has_next"] is False and body["has_prev"] is False
    for item in body["items"]:
        assert "lease_token" not in item
        assert "lease_expires_at" not in item
        assert item["project_id"] == project.id

    page = await client.get(JOBS.format(project_id=project.id), params={"page": 2, "page_size": 2})
    assert page.status_code == 200
    assert len(page.json()["items"]) == 1
    assert page.json()["has_next"] is False and page.json()["has_prev"] is True

    done = await client.get(JOBS.format(project_id=project.id), params={"status": "done"})
    assert done.status_code == 200
    assert [item["status"] for item in done.json()["items"]] == ["DONE"]

    by_chapter = await client.get(JOBS.format(project_id=project.id), params={"chapter_id": chapters[2].id})
    assert by_chapter.status_code == 200
    assert [item["id"] for item in by_chapter.json()["items"]] == [jobs[2].id]

    invalid = await client.get(JOBS.format(project_id=project.id), params={"status": "cancelled"})
    assert invalid.status_code == 400


async def test_job_detail_is_hidden_across_projects_and_users(app, client, db_ops, project_service):
    project, other_project, _, jobs, other_job = await _fixture_jobs(db_ops, project_service)
    _login(app)

    detail = await client.get(JOB.format(project_id=project.id, job_id=jobs[0].id))
    assert detail.status_code == 200
    body = detail.json()
    assert set(body) == {
        "id",
        "project_id",
        "chapter_id",
        "target_revision_id",
        "base_revision_id",
        "status",
        "strategy",
        "evidence_marked_stale",
        "evidence_preserved",
        "attempt_count",
        "max_attempts",
        "last_error",
        "next_retry_at",
        "started_at",
        "finished_at",
        "gmt_created",
        "gmt_updated",
    }

    crossed = await client.get(JOB.format(project_id=project.id, job_id=other_job.id))
    assert crossed.status_code == 404

    _login(app, OTHER_USER)
    hidden = await client.get(JOB.format(project_id=project.id, job_id=jobs[0].id))
    assert hidden.status_code == 404
    hidden_other = await client.get(JOB.format(project_id=other_project.id, job_id=other_job.id))
    assert hidden_other.status_code == 404


# --------------------------------------------------------------------------- #
# Controlled retry
# --------------------------------------------------------------------------- #
async def test_retry_only_requeues_a_failed_job_in_place(app, client, db_ops, project_service, novel_session):
    project, _, _, jobs, _ = await _fixture_jobs(db_ops, project_service)
    failed_job = jobs[2]
    _login(app)

    response = await client.post(RETRY.format(project_id=project.id, job_id=failed_job.id))

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == failed_job.id
    assert body["status"] == "PENDING"
    assert body["attempt_count"] == 0
    stored = (
        (
            await novel_session.execute(
                select(NovelKnowledgeInvalidationJob)
                .where(NovelKnowledgeInvalidationJob.id == failed_job.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .one()
    )
    assert stored.status == InvalidationJobStatus.PENDING

    # A queued job must not be re-run, and a DONE job must never be re-executed.
    pending = await client.post(RETRY.format(project_id=project.id, job_id=jobs[0].id))
    assert pending.status_code == 400
    done = await client.post(RETRY.format(project_id=project.id, job_id=jobs[1].id))
    assert done.status_code == 400


# --------------------------------------------------------------------------- #
# Incremental extraction trigger
# --------------------------------------------------------------------------- #
async def test_extraction_trigger_requires_a_done_job_and_uses_its_revision(
    app, client, db_ops, project_service, novel_session
):
    project, _, _, jobs, _ = await _fixture_jobs(db_ops, project_service)
    done_job = jobs[1]
    _login(app)

    rejected = await client.post(EXTRACT.format(project_id=project.id, job_id=jobs[0].id))
    assert rejected.status_code == 400

    response = await client.post(EXTRACT.format(project_id=project.id, job_id=done_job.id))
    assert response.status_code == 200
    body = response.json()
    assert body["created"] is True
    assert body["run"]["chapter_id"] == done_job.chapter_id
    assert body["run"]["revision_id"] == done_job.target_revision_id
    assert body["run"]["status"] == "PENDING"

    # The same revision / configuration reuses the run (the model is never called
    # twice) and nothing is auto-confirmed.
    again = await client.post(EXTRACT.format(project_id=project.id, job_id=done_job.id))
    assert again.status_code == 200
    assert again.json()["created"] is False
    assert again.json()["run"]["id"] == body["run"]["id"]
