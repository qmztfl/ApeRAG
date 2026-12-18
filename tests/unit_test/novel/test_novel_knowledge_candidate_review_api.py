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

"""API tests for the novel knowledge candidate review endpoints (M2.4.5).

The router is mounted on a minimal FastAPI application; authentication uses the
project's ``required_user`` dependency override and the review service is bound
to the shared in-memory ``novel_session``. The router, the M2.4.2 review
service, the repositories and the models are all real implementations -- the
API is only a transport over the service.
"""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from aperag.db.models import Role, User
from aperag.db.ops import AsyncDatabaseOps
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.diff import sha256_hex
from aperag.novel.knowledge_models import (
    AnalysisSource,
    EntityAliasType,
    KnowledgeReviewStatus,
    NovelEntity,
    NovelEntityAlias,
    NovelEntityType,
    NovelRelationship,
)
from aperag.novel.models import ChapterRevision, RevisionSourceType
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_entity_alias_service import NovelEntityAliasService
from aperag.service.novel_entity_service import NovelEntityService
from aperag.service.novel_evidence_service import NovelEvidenceService
from aperag.service.novel_knowledge_review_service import NovelKnowledgeReviewService
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_relationship_service import NovelRelationshipService
from aperag.views.auth import required_user
from aperag.views.novel import get_review_service
from aperag.views.novel import router as novel_router

USER = "user1"
OTHER_USER = "user2"
QUOTE = "张三看着李四，沉声道：你便是我的徒弟。"
ENTITY_REVIEW = "/api/v1/novel/projects/{project_id}/knowledge/entities/{candidate_id}/review"
ALIAS_REVIEW = "/api/v1/novel/projects/{project_id}/knowledge/aliases/{candidate_id}/review"
RELATIONSHIP_REVIEW = "/api/v1/novel/projects/{project_id}/knowledge/relationships/{candidate_id}/review"


# --------------------------------------------------------------------------- #
# App / auth
# --------------------------------------------------------------------------- #
@pytest.fixture
def app(novel_session):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[get_review_service] = lambda: NovelKnowledgeReviewService(session=novel_session)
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


# --------------------------------------------------------------------------- #
# Data fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def db_ops(novel_session):
    return AsyncDatabaseOps(novel_session)


@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


@pytest.fixture
def chapter_service(novel_session):
    return NovelChapterService(session=novel_session)


@pytest.fixture
def entity_service(novel_session):
    return NovelEntityService(session=novel_session)


@pytest.fixture
def alias_service(novel_session):
    return NovelEntityAliasService(session=novel_session)


@pytest.fixture
def relationship_service(novel_session):
    return NovelRelationshipService(session=novel_session)


@pytest.fixture
def evidence_service(novel_session):
    return NovelEvidenceService(session=novel_session)


@pytest.fixture
def review_service(novel_session):
    return NovelKnowledgeReviewService(session=novel_session)


async def _make_project(project_service, user_id=USER, title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_chapter(db_ops, chapter_service, project_id, title="Chapter"):
    chapter = await chapter_service.create_chapter(project_id, USER, title=title)
    revision = await db_ops.create_chapter_revision(
        ChapterRevision(
            chapter_id=chapter.id,
            revision_number=1,
            content_hash=sha256_hex(f"{project_id}:{chapter.id}"),
            content_path=f"novel/{project_id}/{chapter.id}/body.md",
            content_format="markdown",
            word_count=10,
            source_type=RevisionSourceType.MANUAL,
            created_by=USER,
        )
    )
    await db_ops.update_novel_chapter(chapter.id, project_id, {"current_revision_id": revision.id})
    return chapter, revision


async def _make_entity(entity_service, project_id, name):
    return await entity_service.create_entity(project_id, USER, entity_type=NovelEntityType.CHARACTER, name=name)


async def _attach_evidence(evidence_service, project_id, chapter_id, revision_id, *, kind, target_id, quote=QUOTE):
    evidence = await evidence_service.create_evidence(
        project_id,
        USER,
        chapter_id=chapter_id,
        revision_id=revision_id,
        quote=quote,
        analysis_source=AnalysisSource.AI_EXTRACTED,
    )
    if kind == "entity":
        await evidence_service.link_entity_evidence(project_id, USER, entity_id=target_id, evidence_id=evidence.id)
    elif kind == "alias":
        await evidence_service.link_alias_evidence(project_id, USER, alias_id=target_id, evidence_id=evidence.id)
    else:
        await evidence_service.link_relationship_evidence(
            project_id, USER, relationship_id=target_id, evidence_id=evidence.id
        )
    return evidence


async def _entity_with_evidence(entity_service, evidence_service, chapter, revision, project, name="张三"):
    entity = await _make_entity(entity_service, project.id, name)
    await _attach_evidence(
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        kind="entity",
        target_id=entity.id,
    )
    return entity


@pytest.fixture
async def novel_fixture(db_ops, project_service, chapter_service):
    project = await _make_project(project_service)
    chapter, revision = await _make_chapter(db_ops, chapter_service, project.id)
    other_project = await _make_project(project_service, title="Other Novel")
    other_chapter, other_revision = await _make_chapter(db_ops, chapter_service, other_project.id)
    return {
        "project": project,
        "chapter": chapter,
        "revision": revision,
        "other_project": other_project,
        "other_chapter": other_chapter,
        "other_revision": other_revision,
    }


async def _refresh(session, model, row_id):
    result = await session.execute(select(model).where(model.id == row_id).execution_options(populate_existing=True))
    return result.scalars().one()


# --------------------------------------------------------------------------- #
# Entity: confirm / reject / edit-then-confirm
# --------------------------------------------------------------------------- #
async def test_confirm_entity_candidate_api(
    app, client, novel_session, entity_service, evidence_service, novel_fixture
):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )
    initial_version = entity.row_version

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM", "review_note": "证据充分"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["candidate_type"] == "entity"
    assert body["id"] == entity.id
    assert body["project_id"] == project.id
    assert body["review_status"] == "CONFIRMED"
    assert body["decision"] == "CONFIRM"
    assert body["row_version"] == initial_version + 1
    assert body["reviewed_by"] == USER
    assert body["reviewed_at"] is not None
    assert body["review_note"] == "证据充分"

    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CONFIRMED
    assert refreshed.reviewed_by == USER


async def test_reject_entity_candidate_api(app, client, novel_session, entity_service, evidence_service, novel_fixture):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "REJECT", "review_note": "非主要人物"},
    )

    assert response.status_code == 200
    assert response.json()["review_status"] == "REJECTED"
    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.review_status == KnowledgeReviewStatus.REJECTED
    assert refreshed.gmt_deleted is None


async def test_modify_then_confirm_entity_api(
    app, client, novel_session, entity_service, evidence_service, novel_fixture
):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={
            "decision": "CONFIRM",
            "changes": {"name": "张三丰", "description": "武当宗师", "confidence": 0.8},
        },
    )

    assert response.status_code == 200
    assert response.json()["review_status"] == "CONFIRMED"
    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.name == "张三丰"
    assert refreshed.normalized_name == "张三丰"
    assert refreshed.description == "武当宗师"


async def test_entity_review_rejects_unknown_change_field_api(
    app, client, entity_service, evidence_service, novel_fixture
):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM", "changes": {"project_id": "np-other"}},
    )

    assert response.status_code == 422


async def test_entity_review_rejects_invalid_decision_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "MAYBE"},
    )

    assert response.status_code == 422


# --------------------------------------------------------------------------- #
# Alias: confirm / reject
# --------------------------------------------------------------------------- #
async def _confirmed_entity_with_alias(entity_service, alias_service, evidence_service, novel_fixture, review_service):
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    entity = await _entity_with_evidence(entity_service, evidence_service, chapter, revision, project)
    await review_service.review_entity(entity.id, USER, decision="CONFIRM")
    alias = await alias_service.create_alias(
        project.id, USER, entity_id=entity.id, alias_type=EntityAliasType.NICKNAME, alias_text="三哥"
    )
    await _attach_evidence(
        evidence_service, project.id, chapter.id, revision.id, kind="alias", target_id=alias.id, quote="三哥"
    )
    return entity, alias


async def test_confirm_alias_candidate_api(
    app,
    client,
    novel_session,
    entity_service,
    alias_service,
    evidence_service,
    review_service,
    novel_fixture,
):
    _login(app)
    project = novel_fixture["project"]
    _, alias = await _confirmed_entity_with_alias(
        entity_service, alias_service, evidence_service, novel_fixture, review_service
    )

    response = await client.post(
        ALIAS_REVIEW.format(project_id=project.id, candidate_id=alias.id),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["candidate_type"] == "alias"
    assert body["review_status"] == "CONFIRMED"
    assert body["reviewed_by"] is None
    refreshed = await _refresh(novel_session, NovelEntityAlias, alias.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CONFIRMED


async def test_reject_alias_candidate_api(
    app, client, novel_session, entity_service, alias_service, evidence_service, novel_fixture
):
    _login(app)
    project = novel_fixture["project"]
    entity = await _make_entity(entity_service, project.id, "张三")
    alias = await alias_service.create_alias(
        project.id, USER, entity_id=entity.id, alias_type=EntityAliasType.NICKNAME, alias_text="三哥"
    )

    response = await client.post(
        ALIAS_REVIEW.format(project_id=project.id, candidate_id=alias.id),
        json={"decision": "REJECT"},
    )

    assert response.status_code == 200
    assert response.json()["review_status"] == "REJECTED"
    refreshed = await _refresh(novel_session, NovelEntityAlias, alias.id)
    assert refreshed.review_status == KnowledgeReviewStatus.REJECTED


async def test_alias_confirm_requires_confirmed_entity_api(
    app, client, novel_session, entity_service, alias_service, evidence_service, novel_fixture
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    entity = await _make_entity(entity_service, project.id, "张三")
    alias = await alias_service.create_alias(
        project.id, USER, entity_id=entity.id, alias_type=EntityAliasType.NICKNAME, alias_text="三哥"
    )
    await _attach_evidence(
        evidence_service, project.id, chapter.id, revision.id, kind="alias", target_id=alias.id, quote="三哥"
    )

    response = await client.post(
        ALIAS_REVIEW.format(project_id=project.id, candidate_id=alias.id),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 400
    body = response.json()
    assert body["error_code"] == "NOVEL_INVALID_OPERATION"
    assert body["details"]["reason"] == "entity_not_confirmed"
    refreshed = await _refresh(novel_session, NovelEntityAlias, alias.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CANDIDATE


# --------------------------------------------------------------------------- #
# Relationship: confirm / reject / edit
# --------------------------------------------------------------------------- #
async def _confirmed_pair_with_relationship(
    entity_service, relationship_service, evidence_service, novel_fixture, review_service
):
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    source = await _entity_with_evidence(entity_service, evidence_service, chapter, revision, project, "张三")
    target = await _entity_with_evidence(entity_service, evidence_service, chapter, revision, project, "李四")
    await review_service.review_entity(source.id, USER, decision="CONFIRM")
    await review_service.review_entity(target.id, USER, decision="CONFIRM")
    relationship = await relationship_service.create_relationship(
        project.id,
        USER,
        relationship_type="师徒",
        source_entity_id=source.id,
        target_entity_id=target.id,
        narrative_from_chapter_id=chapter.id,
        narrative_from_revision_id=revision.id,
    )
    await _attach_evidence(
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        kind="relationship",
        target_id=relationship.id,
    )
    return source, target, relationship


async def test_confirm_relationship_candidate_api(
    app,
    client,
    novel_session,
    entity_service,
    relationship_service,
    evidence_service,
    review_service,
    novel_fixture,
):
    _login(app)
    project = novel_fixture["project"]
    _, _, relationship = await _confirmed_pair_with_relationship(
        entity_service, relationship_service, evidence_service, novel_fixture, review_service
    )

    response = await client.post(
        RELATIONSHIP_REVIEW.format(project_id=project.id, candidate_id=relationship.id),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["candidate_type"] == "relationship"
    assert body["review_status"] == "CONFIRMED"
    refreshed = await _refresh(novel_session, NovelRelationship, relationship.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CONFIRMED


async def test_reject_relationship_candidate_api(
    app, client, novel_session, entity_service, relationship_service, evidence_service, novel_fixture
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    relationship = await relationship_service.create_relationship(
        project.id,
        USER,
        relationship_type="师徒",
        source_entity_id=source.id,
        target_entity_id=target.id,
        narrative_from_chapter_id=chapter.id,
        narrative_from_revision_id=revision.id,
    )

    response = await client.post(
        RELATIONSHIP_REVIEW.format(project_id=project.id, candidate_id=relationship.id),
        json={"decision": "REJECT"},
    )

    assert response.status_code == 200
    assert response.json()["review_status"] == "REJECTED"
    refreshed = await _refresh(novel_session, NovelRelationship, relationship.id)
    assert refreshed.review_status == KnowledgeReviewStatus.REJECTED


async def test_modify_then_confirm_relationship_api(
    app,
    client,
    novel_session,
    entity_service,
    relationship_service,
    evidence_service,
    review_service,
    novel_fixture,
):
    _login(app)
    project = novel_fixture["project"]
    _, _, relationship = await _confirmed_pair_with_relationship(
        entity_service, relationship_service, evidence_service, novel_fixture, review_service
    )

    response = await client.post(
        RELATIONSHIP_REVIEW.format(project_id=project.id, candidate_id=relationship.id),
        json={
            "decision": "CONFIRM",
            "changes": {"description": "张三收李四为徒", "confidence": 0.9},
        },
    )

    assert response.status_code == 200
    refreshed = await _refresh(novel_session, NovelRelationship, relationship.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CONFIRMED
    assert refreshed.description == "张三收李四为徒"


async def test_relationship_confirm_requires_confirmed_endpoints_api(
    app, client, novel_session, entity_service, relationship_service, evidence_service, novel_fixture
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    source = await _entity_with_evidence(entity_service, evidence_service, chapter, revision, project, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    relationship = await relationship_service.create_relationship(
        project.id,
        USER,
        relationship_type="师徒",
        source_entity_id=source.id,
        target_entity_id=target.id,
        narrative_from_chapter_id=chapter.id,
        narrative_from_revision_id=revision.id,
    )
    await _attach_evidence(
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        kind="relationship",
        target_id=relationship.id,
    )

    response = await client.post(
        RELATIONSHIP_REVIEW.format(project_id=project.id, candidate_id=relationship.id),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 400
    body = response.json()
    assert body["error_code"] == "NOVEL_INVALID_OPERATION"
    assert body["details"]["reason"] == "endpoint_not_confirmed"
    refreshed = await _refresh(novel_session, NovelRelationship, relationship.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CANDIDATE


# --------------------------------------------------------------------------- #
# Evidence gating
# --------------------------------------------------------------------------- #
async def test_confirm_without_evidence_api(app, client, entity_service, novel_fixture):
    _login(app)
    project = novel_fixture["project"]
    entity = await _make_entity(entity_service, project.id, "张三")

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 400
    body = response.json()
    assert body["error_code"] == "NOVEL_INVALID_OPERATION"
    assert body["details"]["reason"] == "no_valid_evidence"


# --------------------------------------------------------------------------- #
# Authentication / permission / project scoping
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("path", [ENTITY_REVIEW, ALIAS_REVIEW, RELATIONSHIP_REVIEW])
async def test_unauthenticated_review_api(client, novel_fixture, path):
    response = await client.post(
        path.format(project_id=novel_fixture["project"].id, candidate_id="any"),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 401


async def test_review_without_project_permission_api(app, client, entity_service, evidence_service, novel_fixture):
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )
    _login(app, OTHER_USER)

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_ENTITY_NOT_FOUND"


@pytest.mark.parametrize(
    "path,error_code",
    [
        (ENTITY_REVIEW, "NOVEL_ENTITY_NOT_FOUND"),
        (ALIAS_REVIEW, "NOVEL_ENTITY_ALIAS_NOT_FOUND"),
        (RELATIONSHIP_REVIEW, "NOVEL_RELATIONSHIP_NOT_FOUND"),
    ],
)
async def test_review_missing_candidate_api(app, client, novel_fixture, path, error_code):
    _login(app)
    response = await client.post(
        path.format(project_id=novel_fixture["project"].id, candidate_id="missing-id"),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 404
    assert response.json()["error_code"] == error_code


async def test_review_candidate_of_another_project_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project = novel_fixture["project"]
    foreign = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["other_chapter"],
        novel_fixture["other_revision"],
        novel_fixture["other_project"],
    )

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=foreign.id),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_ENTITY_NOT_FOUND"


async def test_reviewer_cannot_be_spoofed_api(
    app, client, novel_session, entity_service, evidence_service, novel_fixture
):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )

    spoofed = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM", "reviewed_by": OTHER_USER},
    )
    assert spoofed.status_code == 422

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM"},
    )
    assert response.status_code == 200
    assert response.json()["reviewed_by"] == USER
    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.reviewed_by == USER


# --------------------------------------------------------------------------- #
# State machine and optimistic locking
# --------------------------------------------------------------------------- #
async def test_duplicate_confirm_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )

    first = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM"},
    )
    second = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM"},
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["error_code"] == "NOVEL_REVIEW_CONFLICT"


async def test_duplicate_reject_api(app, client, entity_service, novel_fixture):
    _login(app)
    project = novel_fixture["project"]
    entity = await _make_entity(entity_service, project.id, "张三")

    first = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "REJECT"},
    )
    second = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "REJECT"},
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["error_code"] == "NOVEL_REVIEW_CONFLICT"


async def test_rejected_then_confirm_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )

    await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "REJECT"},
    )
    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 409
    assert response.json()["error_code"] == "NOVEL_REVIEW_CONFLICT"


async def test_row_version_conflict_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM", "expected_row_version": 99},
    )

    assert response.status_code == 409
    body = response.json()
    assert body["error_code"] == "NOVEL_REVIEW_CONFLICT"
    assert body["details"]["reason"] == "row_version_mismatch"


# --------------------------------------------------------------------------- #
# Response contract / data integrity
# --------------------------------------------------------------------------- #
async def test_review_response_shape_matches_persisted_state_api(
    app, client, novel_session, entity_service, evidence_service, novel_fixture
):
    _login(app)
    project = novel_fixture["project"]
    entity = await _entity_with_evidence(
        entity_service,
        evidence_service,
        novel_fixture["chapter"],
        novel_fixture["revision"],
        project,
    )

    response = await client.post(
        ENTITY_REVIEW.format(project_id=project.id, candidate_id=entity.id),
        json={"decision": "CONFIRM"},
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "candidate_type",
        "id",
        "project_id",
        "review_status",
        "row_version",
        "decision",
        "reviewed_by",
        "reviewed_at",
        "review_note",
    }
    persisted = await _refresh(novel_session, NovelEntity, entity.id)
    assert body["id"] == persisted.id
    assert body["project_id"] == persisted.project_id
    assert body["review_status"] == persisted.review_status
    assert body["row_version"] == persisted.row_version
    assert body["reviewed_by"] == persisted.reviewed_by
    # No chapter body or sensitive user data is exposed.
    assert "hashed_password" not in str(body)
    assert "content" not in body
