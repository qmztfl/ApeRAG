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

"""API tests for the novel knowledge candidate query endpoints (M2.4.4).

The router is mounted on a minimal FastAPI application (the production
``aperag.app`` cannot be imported in the unit-test environment because the
LiteLLM disk cache is unavailable). Authentication is overridden with the
project's own ``required_user`` dependency, and the query service is bound to
the shared in-memory ``novel_session``; the router, service, repository and
models are the real implementations.
"""

import httpx
import pytest
from fastapi import FastAPI

from aperag.db.models import Role, User
from aperag.db.ops import AsyncDatabaseOps
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.diff import sha256_hex
from aperag.novel.knowledge_models import (
    AnalysisSource,
    EntityAliasType,
    KnowledgeReviewStatus,
    NovelEntityType,
)
from aperag.novel.models import ChapterRevision, RevisionSourceType
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_entity_alias_service import NovelEntityAliasService
from aperag.service.novel_entity_service import NovelEntityService
from aperag.service.novel_evidence_service import NovelEvidenceService
from aperag.service.novel_knowledge_candidate_query_service import (
    MAX_PAGE_SIZE,
    NovelKnowledgeCandidateQueryService,
)
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_relationship_service import NovelRelationshipService
from aperag.views.auth import required_user
from aperag.views.novel import get_candidate_query_service
from aperag.views.novel import router as novel_router

USER = "user1"
OTHER_USER = "user2"
QUOTE = "张三看着李四，沉声道：你便是我的徒弟。"
ENTITIES_PATH = "/api/v1/novel/projects/{project_id}/knowledge/entities"
ALIASES_PATH = "/api/v1/novel/projects/{project_id}/knowledge/aliases"
RELATIONSHIPS_PATH = "/api/v1/novel/projects/{project_id}/knowledge/relationships"


# --------------------------------------------------------------------------- #
# App / client fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def app(novel_session):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[get_candidate_query_service] = lambda: NovelKnowledgeCandidateQueryService(
        session=novel_session
    )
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
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


@pytest.fixture
def db_ops(novel_session):
    return AsyncDatabaseOps(novel_session)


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


async def _make_entity(entity_service, project_id, name, *, status=KnowledgeReviewStatus.CANDIDATE):
    return await entity_service.create_entity(
        project_id, USER, entity_type=NovelEntityType.CHARACTER, name=name, review_status=status
    )


async def _attach_evidence(
    evidence_service, project_id, chapter_id, revision_id, *, kind="entity", target_id=None, quote=QUOTE
):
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


# --------------------------------------------------------------------------- #
# 1-3. Happy path for each candidate kind
# --------------------------------------------------------------------------- #
async def test_list_entity_candidates_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    entity = await _make_entity(entity_service, project.id, "张三")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=entity.id)

    response = await client.get(ENTITIES_PATH.format(project_id=project.id))

    assert response.status_code == 200
    body = response.json()
    assert body["candidate_type"] == "entity"
    assert body["total"] == 1
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["total_pages"] == 1
    assert body["has_next"] is False
    assert body["has_prev"] is False
    item = body["items"][0]
    assert item["id"] == entity.id
    assert item["candidate_type"] == "entity"
    assert item["review_status"] == "CANDIDATE"
    assert item["name"] == "张三"
    assert item["evidence_count"] == 1
    assert item["evidence"][0]["quote"] == QUOTE


async def test_list_alias_candidates_api(app, client, entity_service, alias_service, evidence_service, novel_fixture):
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
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        kind="alias",
        target_id=alias.id,
        quote="三哥",
    )

    response = await client.get(ALIASES_PATH.format(project_id=project.id))

    assert response.status_code == 200
    body = response.json()
    assert body["candidate_type"] == "alias"
    item = body["items"][0]
    assert item["id"] == alias.id
    assert item["alias_text"] == "三哥"
    assert item["alias_type"] == "NICKNAME"
    assert item["entity_id"] == entity.id
    assert item["entity_name"] == "张三"
    assert item["evidence"][0]["quote"] == "三哥"


async def test_list_relationship_candidates_api(
    app, client, entity_service, relationship_service, evidence_service, novel_fixture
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
    await _attach_evidence(
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        kind="relationship",
        target_id=relationship.id,
    )

    response = await client.get(RELATIONSHIPS_PATH.format(project_id=project.id))

    assert response.status_code == 200
    body = response.json()
    assert body["candidate_type"] == "relationship"
    item = body["items"][0]
    assert item["id"] == relationship.id
    assert item["relationship_type"] == "师徒"
    assert item["source_entity_name"] == "张三"
    assert item["target_entity_name"] == "李四"
    assert item["narrative_from_revision_id"] == revision.id


# --------------------------------------------------------------------------- #
# 4-8. Filters
# --------------------------------------------------------------------------- #
async def test_review_status_filter_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    pending = await _make_entity(entity_service, project.id, "张三")
    confirmed = await _make_entity(entity_service, project.id, "李四", status=KnowledgeReviewStatus.CONFIRMED)
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=pending.id)
    await _attach_evidence(
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        target_id=confirmed.id,
        quote="李四叩首",
    )

    response = await client.get(ENTITIES_PATH.format(project_id=project.id), params={"review_status": "confirmed"})

    assert response.status_code == 200
    body = response.json()
    assert body["review_status"] == "CONFIRMED"
    assert [item["id"] for item in body["items"]] == [confirmed.id]


async def test_chapter_filter_api(
    app, client, db_ops, chapter_service, entity_service, evidence_service, novel_fixture
):
    _login(app)
    project = novel_fixture["project"]
    other_chapter, other_revision = await _make_chapter(db_ops, chapter_service, project.id, "Chapter 2")
    local = await _make_entity(entity_service, project.id, "张三")
    foreign = await _make_entity(entity_service, project.id, "李四")
    await _attach_evidence(
        evidence_service,
        project.id,
        novel_fixture["chapter"].id,
        novel_fixture["revision"].id,
        target_id=local.id,
    )
    await _attach_evidence(
        evidence_service,
        project.id,
        other_chapter.id,
        other_revision.id,
        target_id=foreign.id,
        quote="李四叩首",
    )

    response = await client.get(ENTITIES_PATH.format(project_id=project.id), params={"chapter_id": other_chapter.id})

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [foreign.id]


async def test_revision_filter_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    entity = await _make_entity(entity_service, project.id, "张三")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=entity.id)

    response = await client.get(ENTITIES_PATH.format(project_id=project.id), params={"revision_id": revision.id})

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [entity.id]


async def test_evidence_filter_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    first = await _make_entity(entity_service, project.id, "张三")
    second = await _make_entity(entity_service, project.id, "李四")
    evidence = await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=first.id)
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=second.id, quote="李四叩首")

    response = await client.get(ENTITIES_PATH.format(project_id=project.id), params={"evidence_id": evidence.id})

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [first.id]
    assert response.json()["items"][0]["evidence"][0]["evidence_id"] == evidence.id


async def test_combined_filters_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    pending = await _make_entity(entity_service, project.id, "张三")
    confirmed = await _make_entity(entity_service, project.id, "李四", status=KnowledgeReviewStatus.CONFIRMED)
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=pending.id)
    await _attach_evidence(
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        target_id=confirmed.id,
        quote="李四叩首",
    )

    response = await client.get(
        ENTITIES_PATH.format(project_id=project.id),
        params={
            "review_status": "CANDIDATE",
            "chapter_id": chapter.id,
            "revision_id": revision.id,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [pending.id]


# --------------------------------------------------------------------------- #
# 9-11. Pagination and parameter validation
# --------------------------------------------------------------------------- #
async def test_pagination_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    for index, name in enumerate(["甲", "乙", "丙"]):
        entity = await _make_entity(entity_service, project.id, name)
        await _attach_evidence(
            evidence_service,
            project.id,
            chapter.id,
            revision.id,
            target_id=entity.id,
            quote=f"证据{index}",
        )

    first = await client.get(ENTITIES_PATH.format(project_id=project.id), params={"page": 1, "page_size": 2})
    second = await client.get(ENTITIES_PATH.format(project_id=project.id), params={"page": 2, "page_size": 2})

    assert first.status_code == 200 and second.status_code == 200
    first_body, second_body = first.json(), second.json()
    assert first_body["total"] == 3 and first_body["total_pages"] == 2
    assert first_body["has_next"] is True and first_body["has_prev"] is False
    assert len(first_body["items"]) == 2 and len(second_body["items"]) == 1
    assert second_body["has_next"] is False and second_body["has_prev"] is True


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"page": -2},
        {"page_size": 0},
        {"page_size": MAX_PAGE_SIZE + 1},
    ],
)
async def test_invalid_pagination_api(app, client, novel_fixture, params):
    _login(app)
    response = await client.get(ENTITIES_PATH.format(project_id=novel_fixture["project"].id), params=params)

    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["error_code"] == "INVALID_PARAMETER"
    assert body["path"] == ENTITIES_PATH.format(project_id=novel_fixture["project"].id)


async def test_invalid_review_status_api(app, client, novel_fixture):
    _login(app)
    response = await client.get(
        ENTITIES_PATH.format(project_id=novel_fixture["project"].id),
        params={"review_status": "NOT_A_STATUS"},
    )

    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["error_code"] == "INVALID_PARAMETER"


# --------------------------------------------------------------------------- #
# 12-16. Authentication and project permission
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("path", [ENTITIES_PATH, ALIASES_PATH, RELATIONSHIPS_PATH])
async def test_unauthenticated_api(client, novel_fixture, path):
    response = await client.get(path.format(project_id=novel_fixture["project"].id))

    assert response.status_code == 401


@pytest.mark.parametrize("path", [ENTITIES_PATH, ALIASES_PATH, RELATIONSHIPS_PATH])
async def test_project_without_permission_api(app, client, novel_fixture, path):
    _login(app, OTHER_USER)
    response = await client.get(path.format(project_id=novel_fixture["project"].id))

    assert response.status_code == 404
    body = response.json()
    assert body["success"] is False
    assert body["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


async def test_cross_user_isolation_api(app, client, entity_service, evidence_service, novel_fixture):
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    entity = await _make_entity(entity_service, project.id, "张三")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=entity.id)

    _login(app, OTHER_USER)
    denied = await client.get(ENTITIES_PATH.format(project_id=project.id))
    assert denied.status_code == 404

    _login(app, USER)
    allowed = await client.get(ENTITIES_PATH.format(project_id=project.id))
    assert allowed.status_code == 200
    assert [item["id"] for item in allowed.json()["items"]] == [entity.id]


async def test_cross_project_isolation_api(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    other_project, other_chapter, other_revision = (
        novel_fixture["other_project"],
        novel_fixture["other_chapter"],
        novel_fixture["other_revision"],
    )
    local = await _make_entity(entity_service, project.id, "张三")
    foreign = await _make_entity(entity_service, other_project.id, "李四")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=local.id)
    await _attach_evidence(
        evidence_service,
        other_project.id,
        other_chapter.id,
        other_revision.id,
        target_id=foreign.id,
        quote="李四叩首",
    )

    local_response = await client.get(ENTITIES_PATH.format(project_id=project.id))
    foreign_response = await client.get(ENTITIES_PATH.format(project_id=other_project.id))

    assert [item["id"] for item in local_response.json()["items"]] == [local.id]
    assert [item["id"] for item in foreign_response.json()["items"]] == [foreign.id]


async def test_unknown_project_api(app, client):
    _login(app)
    response = await client.get(ENTITIES_PATH.format(project_id="np-does-not-exist"))

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_PROJECT_NOT_FOUND"


# --------------------------------------------------------------------------- #
# 17-19. Foreign chapter / revision / evidence
# --------------------------------------------------------------------------- #
async def test_foreign_chapter_api(app, client, novel_fixture):
    _login(app)
    response = await client.get(
        ENTITIES_PATH.format(project_id=novel_fixture["project"].id),
        params={"chapter_id": novel_fixture["other_chapter"].id},
    )

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOVEL_CHAPTER_NOT_FOUND"


async def test_foreign_revision_api(app, client, db_ops, chapter_service, novel_fixture):
    _login(app)
    project = novel_fixture["project"]
    local_chapter, _ = await _make_chapter(db_ops, chapter_service, project.id, "Chapter 2")

    foreign = await client.get(
        ENTITIES_PATH.format(project_id=project.id),
        params={"revision_id": novel_fixture["other_revision"].id},
    )
    mismatched = await client.get(
        ENTITIES_PATH.format(project_id=project.id),
        params={"chapter_id": local_chapter.id, "revision_id": novel_fixture["revision"].id},
    )
    missing = await client.get(ENTITIES_PATH.format(project_id=project.id), params={"revision_id": "cr-missing"})

    for response in (foreign, mismatched, missing):
        assert response.status_code == 404
        assert response.json()["error_code"] == "NOVEL_REVISION_NOT_FOUND"


async def test_foreign_evidence_api(app, client, evidence_service, novel_fixture):
    _login(app)
    other_project, other_chapter, other_revision = (
        novel_fixture["other_project"],
        novel_fixture["other_chapter"],
        novel_fixture["other_revision"],
    )
    foreign_evidence = await evidence_service.create_evidence(
        other_project.id,
        USER,
        chapter_id=other_chapter.id,
        revision_id=other_revision.id,
        quote="李四叩首",
    )

    for path in (ENTITIES_PATH, ALIASES_PATH, RELATIONSHIPS_PATH):
        response = await client.get(
            path.format(project_id=novel_fixture["project"].id),
            params={"evidence_id": foreign_evidence.id},
        )
        assert response.status_code == 404
        assert response.json()["error_code"] == "NOVEL_EVIDENCE_NOT_FOUND"


# --------------------------------------------------------------------------- #
# 20-21. Response contract
# --------------------------------------------------------------------------- #
async def test_response_matches_service_result_model(
    app, client, novel_session, entity_service, evidence_service, novel_fixture
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    entity = await _make_entity(entity_service, project.id, "张三")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=entity.id)

    service_result = await NovelKnowledgeCandidateQueryService(session=novel_session).list_entity_candidates(
        project.id, USER
    )
    expected = service_result.model_dump(mode="json")

    response = await client.get(ENTITIES_PATH.format(project_id=project.id))

    assert response.status_code == 200
    assert response.json() == expected
    assert set(expected) >= {
        "candidate_type",
        "review_status",
        "items",
        "total",
        "page",
        "page_size",
        "total_pages",
        "has_next",
        "has_prev",
    }
    assert set(expected["items"][0]) >= {
        "candidate_type",
        "id",
        "review_status",
        "evidence",
        "evidence_count",
    }


async def test_evidence_summary_has_no_chapter_body(app, client, entity_service, evidence_service, novel_fixture):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    entity = await _make_entity(entity_service, project.id, "张三")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=entity.id)

    body = (await client.get(ENTITIES_PATH.format(project_id=project.id))).json()
    summary = body["items"][0]["evidence"][0]

    assert set(summary) == {
        "evidence_id",
        "chapter_id",
        "chapter_title",
        "revision_id",
        "revision_number",
        "evidence_type",
        "analysis_source",
        "link_type",
        "quote",
        "span_start",
        "span_end",
        "validity_status",
    }
    assert "content" not in summary
    assert summary["quote"] == QUOTE
