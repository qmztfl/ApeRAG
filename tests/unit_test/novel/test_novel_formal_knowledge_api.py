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

"""API tests for the formal knowledge query & governance surface (M2.7.4).

Covers the behaviours that carry business risk:

- formal reads never return candidate / rejected / merged / soft-deleted rows
  or rows without valid evidence;
- entity detail only inlines confirmed+valid aliases, relationships and
  evidence, and hides non-formal entities behind a uniform 404;
- the merge endpoint delegates to the existing merge service (identity and
  version checks happen in front of it) and keeps the audit trail readable;
- duplicate suggestions are conservative, pair-unique and never mutate
  knowledge;
- the review-log read is paginated, project-scoped and snapshot-based.

The production app cannot be imported in the unit-test environment, so the
router is mounted on a minimal FastAPI app and the query service is bound to the
shared in-memory session.
"""

import httpx
import pytest
from fastapi import FastAPI

from aperag.db.models import Role, User
from aperag.db.ops import AsyncDatabaseOps
from aperag.exception_handlers import register_exception_handlers
from aperag.novel.diff import sha256_hex
from aperag.novel.knowledge_extraction import PlanEntity
from aperag.novel.knowledge_models import (
    AnalysisSource,
    EntityAliasType,
    EvidenceValidityStatus,
    KnowledgeReviewStatus,
    NovelEntityType,
)
from aperag.novel.models import ChapterRevision, RevisionSourceType
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_entity_alias_service import NovelEntityAliasService
from aperag.service.novel_entity_merge_service import NovelEntityMergeService
from aperag.service.novel_entity_service import NovelEntityService
from aperag.service.novel_evidence_service import NovelEvidenceService
from aperag.service.novel_knowledge_extraction_service import NovelKnowledgeExtractionService
from aperag.service.novel_knowledge_query_service import NovelKnowledgeQueryService
from aperag.service.novel_knowledge_review_service import (
    NovelKnowledgeReviewService,
    ReviewDecision,
)
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_relationship_service import NovelRelationshipService
from aperag.views.auth import required_user
from aperag.views.novel import get_knowledge_query_service
from aperag.views.novel import router as novel_router

USER = "user1"
OTHER_USER = "user2"
QUOTE = "张三看着李四，沉声道：你便是我的徒弟。"

FORMAL_ENTITIES = "/api/v1/novel/projects/{project_id}/knowledge/formal/entities"
FORMAL_ENTITY = "/api/v1/novel/projects/{project_id}/knowledge/formal/entities/{entity_id}"
FORMAL_RELATIONSHIPS = "/api/v1/novel/projects/{project_id}/knowledge/formal/relationships"
MERGE = "/api/v1/novel/projects/{project_id}/knowledge/formal/entities/{entity_id}/merge"
MERGE_HISTORY = "/api/v1/novel/projects/{project_id}/knowledge/formal/entities/{entity_id}/merge-history"
DUPLICATES = "/api/v1/novel/projects/{project_id}/knowledge/formal/entities/duplicate-suggestions"
REVIEW_LOGS = "/api/v1/novel/projects/{project_id}/knowledge/review-logs"


# --------------------------------------------------------------------------- #
# App / client fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def app(novel_session):
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(novel_router, prefix="/api/v1")
    application.dependency_overrides[get_knowledge_query_service] = lambda: NovelKnowledgeQueryService(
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
# Service / data fixtures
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


@pytest.fixture
def merge_service(novel_session):
    return NovelEntityMergeService(session=novel_session)


async def _make_project(project_service, title="Novel", user_id=USER):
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


async def _make_entity(
    entity_service,
    project_id,
    name,
    *,
    status=KnowledgeReviewStatus.CANDIDATE,
    entity_type=NovelEntityType.CHARACTER,
):
    return await entity_service.create_entity(
        project_id, USER, entity_type=entity_type, name=name, review_status=status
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


async def _make_confirmed_entity(
    entity_service,
    review_service,
    evidence_service,
    chapter_id,
    revision_id,
    name,
    *,
    project_id,
    entity_type=NovelEntityType.CHARACTER,
    evidence_count=1,
):
    entity = await _make_entity(entity_service, project_id, name, entity_type=entity_type)
    for index in range(evidence_count):
        await _attach_evidence(
            evidence_service,
            project_id,
            chapter_id,
            revision_id,
            target_id=entity.id,
            quote=f"{QUOTE}{entity.id}-{index}",
        )
    return await review_service.review_entity(entity.id, USER, decision=ReviewDecision.CONFIRM, project_id=project_id)


@pytest.fixture
async def novel_fixture(db_ops, project_service, chapter_service):
    project = await _make_project(project_service)
    chapter, revision = await _make_chapter(db_ops, chapter_service, project.id)
    other_chapter, other_revision = await _make_chapter(db_ops, chapter_service, project.id, title="Chapter 2")
    other_project = await _make_project(project_service, title="Other Novel")
    other_chapter_p, other_revision_p = await _make_chapter(db_ops, chapter_service, other_project.id)
    return {
        "project": project,
        "chapter": chapter,
        "revision": revision,
        "other_chapter": other_chapter,
        "other_revision": other_revision,
        "other_project": other_project,
        "other_chapter_p": other_chapter_p,
        "other_revision_p": other_revision_p,
    }


async def _confirm_alias(
    alias_service,
    review_service,
    evidence_service,
    chapter_id,
    revision_id,
    project_id,
    *,
    entity_id,
    alias_type,
    alias_text,
):
    alias = await alias_service.create_alias(
        project_id, USER, entity_id=entity_id, alias_type=alias_type, alias_text=alias_text
    )
    await _attach_evidence(
        evidence_service,
        project_id,
        chapter_id,
        revision_id,
        kind="alias",
        target_id=alias.id,
        quote=alias.alias_text,
    )
    return await review_service.review_alias(alias.id, USER, decision=ReviewDecision.CONFIRM, project_id=project_id)


async def _confirm_relationship(
    relationship_service, review_service, evidence_service, chapter_id, revision_id, project_id, **kwargs
):
    relationship = await relationship_service.create_relationship(project_id, USER, **kwargs)
    await _attach_evidence(
        evidence_service,
        project_id,
        chapter_id,
        revision_id,
        kind="relationship",
        target_id=relationship.id,
    )
    return await review_service.review_relationship(
        relationship.id, USER, decision=ReviewDecision.CONFIRM, project_id=project_id
    )


# --------------------------------------------------------------------------- #
# 1. Formal entity list filtering
# --------------------------------------------------------------------------- #
async def test_formal_entity_list_excludes_non_formal_knowledge(
    app, client, db_ops, entity_service, review_service, evidence_service, merge_service, novel_fixture
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "李四", project_id=project.id
    )

    candidate = await _make_entity(entity_service, project.id, "候选者")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=candidate.id)

    rejected = await _make_entity(entity_service, project.id, "被拒绝者")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=rejected.id)
    await review_service.review_entity(rejected.id, USER, decision=ReviewDecision.REJECT, project_id=project.id)

    merged_source = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "合并源", project_id=project.id
    )
    merged_target = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "合并目标", project_id=project.id
    )
    await merge_service.merge_entities(project.id, USER, merged_source.id, merged_target.id)

    await _make_entity(entity_service, project.id, "无证据者", status=KnowledgeReviewStatus.CONFIRMED)

    deleted = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "已删除者", project_id=project.id
    )
    await db_ops.soft_delete_novel_entity(deleted.id, project.id)

    response = await client.get(FORMAL_ENTITIES.format(project_id=project.id))

    assert response.status_code == 200
    body = response.json()
    names = [item["name"] for item in body["items"]]
    assert set(names) == {"张三", "李四", "合并目标"}
    for item in body["items"]:
        assert item["entity_type"] == "CHARACTER"
        assert item["evidence_count"] >= 1
    assert body["total"] == 3

    keyword_body = (await client.get(FORMAL_ENTITIES.format(project_id=project.id), params={"keyword": "张"})).json()
    assert [item["name"] for item in keyword_body["items"]] == ["张三"]


async def test_formal_entity_list_supports_alias_keyword_type_chapter_and_sort(
    app,
    client,
    entity_service,
    alias_service,
    review_service,
    evidence_service,
    novel_fixture,
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    zhangsan = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    await _confirm_alias(
        alias_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        project.id,
        entity_id=zhangsan.id,
        alias_type=EntityAliasType.NICKNAME,
        alias_text="三哥",
    )
    await _make_confirmed_entity(
        entity_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        "青云山",
        project_id=project.id,
        entity_type=NovelEntityType.LOCATION,
    )
    second_only = await _make_confirmed_entity(
        entity_service,
        review_service,
        evidence_service,
        novel_fixture["other_chapter"].id,
        novel_fixture["other_revision"].id,
        "第二章人物",
        project_id=project.id,
    )

    alias_hit = (await client.get(FORMAL_ENTITIES.format(project_id=project.id), params={"keyword": "三哥"})).json()
    assert [item["name"] for item in alias_hit["items"]] == ["张三"]

    type_hit = (
        await client.get(FORMAL_ENTITIES.format(project_id=project.id), params={"entity_type": "location"})
    ).json()
    assert [item["name"] for item in type_hit["items"]] == ["青云山"]

    chapter_hit = (
        await client.get(
            FORMAL_ENTITIES.format(project_id=project.id), params={"chapter_id": novel_fixture["other_chapter"].id}
        )
    ).json()
    assert [item["name"] for item in chapter_hit["items"]] == ["第二章人物"]
    assert second_only.id == chapter_hit["items"][0]["id"]

    descending = (await client.get(FORMAL_ENTITIES.format(project_id=project.id), params={"sort": "name_desc"})).json()
    names = [item["name"] for item in descending["items"]]
    assert names == sorted(names, reverse=True)

    bad_sort = await client.get(FORMAL_ENTITIES.format(project_id=project.id), params={"sort": "nope"})
    assert bad_sort.status_code == 400


async def test_formal_entity_list_is_project_scoped(
    app, client, entity_service, novel_fixture, review_service, evidence_service
):
    _login(app, OTHER_USER)
    project = novel_fixture["project"]
    response = await client.get(FORMAL_ENTITIES.format(project_id=project.id))
    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# 2. Formal entity detail
# --------------------------------------------------------------------------- #
async def test_formal_entity_detail_only_inlines_current_knowledge(
    app,
    client,
    db_ops,
    entity_service,
    alias_service,
    relationship_service,
    review_service,
    evidence_service,
    novel_fixture,
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    zhangsan = await _make_confirmed_entity(
        entity_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        "张三",
        project_id=project.id,
        evidence_count=2,
    )
    lisi = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "李四", project_id=project.id
    )

    await _confirm_alias(
        alias_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        project.id,
        entity_id=zhangsan.id,
        alias_type=EntityAliasType.NICKNAME,
        alias_text="三哥",
    )
    pending_alias = await alias_service.create_alias(
        project.id, USER, entity_id=zhangsan.id, alias_type=EntityAliasType.NICKNAME, alias_text="小张"
    )
    await _attach_evidence(
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        kind="alias",
        target_id=pending_alias.id,
        quote="小张",
    )

    await _confirm_relationship(
        relationship_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        project.id,
        relationship_type="师徒",
        source_entity_id=zhangsan.id,
        target_entity_id=lisi.id,
    )
    # A secondary character is confirmed, referenced by a confirmed
    # relationship, and then soft-deleted: the relationship loses one formal
    # endpoint and must disappear from the detail.
    secondary = await _make_confirmed_entity(
        entity_service,
        review_service,
        evidence_service,
        novel_fixture["other_chapter"].id,
        novel_fixture["other_revision"].id,
        "王五",
        project_id=project.id,
    )
    await _confirm_relationship(
        relationship_service,
        review_service,
        evidence_service,
        novel_fixture["other_chapter"].id,
        novel_fixture["other_revision"].id,
        project.id,
        relationship_type="仇敌",
        source_entity_id=zhangsan.id,
        target_entity_id=secondary.id,
    )
    await db_ops.soft_delete_novel_entity(secondary.id, project.id)
    candidate = await _make_entity(entity_service, project.id, "候选者")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=candidate.id)

    # One of the two entity evidences stops being a current fact.
    zhangsan_evidence_ids = {
        link.evidence_id for link in await evidence_service.list_links_by_target(project.id, USER, zhangsan.id)
    }
    stale_id = sorted(zhangsan_evidence_ids)[0]
    await db_ops.update_novel_evidence(stale_id, project.id, {"validity_status": EvidenceValidityStatus.STALE})

    response = await client.get(FORMAL_ENTITY.format(project_id=project.id, entity_id=zhangsan.id))

    assert response.status_code == 200
    detail = response.json()
    assert detail["entity"]["id"] == zhangsan.id
    assert detail["entity"]["alias_count"] == 1
    assert detail["entity"]["relationship_count"] == 1
    assert detail["entity"]["evidence_count"] == 1
    assert [alias["alias_text"] for alias in detail["aliases"]] == ["三哥"]
    assert [item["relationship_type"] for item in detail["relationships"]] == ["师徒"]
    assert detail["relationships"][0]["target_entity_name"] == "李四"
    assert len(detail["evidence"]) == 1
    assert detail["evidence"][0]["validity_status"] == "VALID"
    assert detail["evidence"][0]["revision_id"] == revision.id
    assert detail["merge_history"] == []

    # candidate row is a 404 like any other non-formal row
    assert (await client.get(FORMAL_ENTITY.format(project_id=project.id, entity_id=candidate.id))).status_code == 404
    # other project cannot read it
    assert (
        await client.get(FORMAL_ENTITY.format(project_id=novel_fixture["other_project"].id, entity_id=zhangsan.id))
    ).status_code == 404
    assert (
        await client.get(FORMAL_ENTITY.format(project_id=project.id, entity_id="np-does-not-exist"))
    ).status_code == 404


async def test_formal_entity_detail_hides_merged_entity(
    app, client, entity_service, review_service, evidence_service, merge_service, novel_fixture
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    source = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "合并源", project_id=project.id
    )
    target = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "合并目标", project_id=project.id
    )
    await merge_service.merge_entities(project.id, USER, source.id, target.id)

    assert (await client.get(FORMAL_ENTITY.format(project_id=project.id, entity_id=source.id))).status_code == 404
    surviving = await client.get(FORMAL_ENTITY.format(project_id=project.id, entity_id=target.id))
    assert surviving.status_code == 200
    detail = surviving.json()
    assert len(detail["merge_history"]) == 1
    assert detail["merge_history"][0]["source_entity_id"] == source.id
    assert detail["merge_history"][0]["target_entity_id"] == target.id


# --------------------------------------------------------------------------- #
# 3. Formal relationship list
# --------------------------------------------------------------------------- #
async def test_formal_relationship_list_requires_formal_endpoints(
    app,
    client,
    entity_service,
    relationship_service,
    review_service,
    evidence_service,
    db_ops,
    novel_fixture,
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    zhangsan = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    lisi = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "李四", project_id=project.id
    )
    secondary = await _make_confirmed_entity(
        entity_service,
        review_service,
        evidence_service,
        novel_fixture["other_chapter"].id,
        novel_fixture["other_revision"].id,
        "王五",
        project_id=project.id,
    )

    formal = await _confirm_relationship(
        relationship_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        project.id,
        relationship_type="师徒",
        source_entity_id=zhangsan.id,
        target_entity_id=lisi.id,
    )
    await _confirm_relationship(
        relationship_service,
        review_service,
        evidence_service,
        novel_fixture["other_chapter"].id,
        novel_fixture["other_revision"].id,
        project.id,
        relationship_type="仇敌",
        source_entity_id=zhangsan.id,
        target_entity_id=secondary.id,
    )
    # soft-deleting an endpoint removes the relationship from the formal view
    await db_ops.soft_delete_novel_entity(secondary.id, project.id)

    body = (await client.get(FORMAL_RELATIONSHIPS.format(project_id=project.id))).json()
    assert [item["id"] for item in body["items"]] == [formal.id]
    assert body["items"][0]["source_entity_name"] == "张三"
    assert body["items"][0]["evidence_count"] == 1

    assert (
        await client.get(FORMAL_RELATIONSHIPS.format(project_id=project.id), params={"entity_id": secondary.id})
    ).status_code == 404
    assert (await client.get(FORMAL_RELATIONSHIPS.format(project_id=project.id), params={"entity_id": lisi.id})).json()[
        "total"
    ] == 1
    assert (
        await client.get(FORMAL_RELATIONSHIPS.format(project_id=project.id), params={"relationship_type": "仇敌"})
    ).json()["total"] == 0
    assert (
        await client.get(FORMAL_RELATIONSHIPS.format(project_id=project.id), params={"chapter_id": chapter.id})
    ).json()["total"] == 1
    assert (
        await client.get(
            FORMAL_RELATIONSHIPS.format(project_id=project.id), params={"chapter_id": novel_fixture["other_chapter"].id}
        )
    ).json()["total"] == 0
    assert (
        await client.get(FORMAL_RELATIONSHIPS.format(project_id=project.id), params={"entity_id": "np-missing"})
    ).status_code == 404


# --------------------------------------------------------------------------- #
# 4. Entity merge API
# --------------------------------------------------------------------------- #
async def test_merge_api_migrates_knowledge_and_keeps_history(
    app,
    client,
    db_ops,
    entity_service,
    alias_service,
    review_service,
    evidence_service,
    novel_fixture,
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    source = await _make_confirmed_entity(
        entity_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        "张老三",
        project_id=project.id,
        evidence_count=2,
    )
    target = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    await _confirm_alias(
        alias_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        project.id,
        entity_id=source.id,
        alias_type=EntityAliasType.NICKNAME,
        alias_text="三哥",
    )

    response = await client.post(
        MERGE.format(project_id=project.id, entity_id=source.id),
        json={
            "target_entity_id": target.id,
            "note": "同一人物",
            "expected_source_version": source.row_version,
            "expected_target_version": target.row_version,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["source_entity_id"] == source.id
    assert body["target_entity_id"] == target.id
    assert body["source_status"] == "MERGED"
    assert body["target_status"] == "CONFIRMED"
    assert body["already_merged"] is False
    assert body["operated_by"] == USER
    assert body["reason"] == "同一人物"
    assert body["merge_type"] == "MANUAL_MERGE"
    assert body["stats"]["entity_evidence_migrated"] == 2

    # formal reads follow the merge immediately
    listing = (await client.get(FORMAL_ENTITIES.format(project_id=project.id))).json()
    assert [item["name"] for item in listing["items"]] == ["张三"]
    assert (await client.get(FORMAL_ENTITY.format(project_id=project.id, entity_id=source.id))).status_code == 404

    history = (await client.get(MERGE_HISTORY.format(project_id=project.id, entity_id=source.id))).json()
    assert history["total"] == 1
    entry = history["items"][0]
    assert entry["id"] == body["merge_log_id"]
    assert entry["source_entity_id"] == source.id
    assert entry["target_entity_id"] == target.id
    assert entry["reason"] == "同一人物"
    assert entry["operated_by"] == USER

    # the surviving entity also sees the log
    reverse = (await client.get(MERGE_HISTORY.format(project_id=project.id, entity_id=target.id))).json()
    assert reverse["total"] == 1


async def test_merge_api_guards(app, client, entity_service, review_service, evidence_service, novel_fixture):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    source = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "甲", project_id=project.id
    )
    target = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "乙", project_id=project.id
    )
    candidate = await _make_entity(entity_service, project.id, "丙")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=candidate.id)
    outside = await _make_confirmed_entity(
        entity_service,
        review_service,
        evidence_service,
        novel_fixture["other_chapter_p"].id,
        novel_fixture["other_revision_p"].id,
        "外部",
        project_id=novel_fixture["other_project"].id,
    )

    self_merge = await client.post(
        MERGE.format(project_id=project.id, entity_id=source.id),
        json={"target_entity_id": source.id},
    )
    assert self_merge.status_code == 400
    assert self_merge.json()["error_code"] == "NOVEL_INVALID_OPERATION"

    cross_project = await client.post(
        MERGE.format(project_id=project.id, entity_id=source.id),
        json={"target_entity_id": outside.id},
    )
    assert cross_project.status_code == 404
    assert cross_project.json()["error_code"] == "NOVEL_ENTITY_NOT_FOUND"

    candidate_source = await client.post(
        MERGE.format(project_id=project.id, entity_id=candidate.id),
        json={"target_entity_id": target.id},
    )
    assert candidate_source.status_code == 400

    stale_version = await client.post(
        MERGE.format(project_id=project.id, entity_id=source.id),
        json={"target_entity_id": target.id, "expected_source_version": source.row_version + 5},
    )
    assert stale_version.status_code == 409
    assert stale_version.json()["error_code"] == "NOVEL_ENTITY_MERGE_CONFLICT"

    # forged identity fields are rejected by the payload model
    forged = await client.post(
        MERGE.format(project_id=project.id, entity_id=source.id),
        json={"target_entity_id": target.id, "reviewed_by": OTHER_USER},
    )
    assert forged.status_code == 422

    # the cross-project entity is untouched by the failed calls
    outside_history = await client.get(
        MERGE_HISTORY.format(project_id=novel_fixture["other_project"].id, entity_id=outside.id)
    )
    assert outside_history.status_code == 200
    assert outside_history.json()["total"] == 0


async def test_merge_api_rejects_type_mismatch(
    app, client, entity_service, review_service, evidence_service, novel_fixture
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    character = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    location = await _make_confirmed_entity(
        entity_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        "青云山",
        project_id=project.id,
        entity_type=NovelEntityType.LOCATION,
    )

    response = await client.post(
        MERGE.format(project_id=project.id, entity_id=character.id),
        json={"target_entity_id": location.id},
    )

    assert response.status_code == 400
    assert response.json()["error_code"] == "NOVEL_ENTITY_TYPE_MISMATCH"


# --------------------------------------------------------------------------- #
# 5. Duplicate suggestions
# --------------------------------------------------------------------------- #
async def test_duplicate_suggestions_are_conservative(
    app,
    client,
    db_ops,
    entity_service,
    alias_service,
    review_service,
    evidence_service,
    merge_service,
    novel_fixture,
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    first = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    second = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    third = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "三哥", project_id=project.id
    )
    await _confirm_alias(
        alias_service,
        review_service,
        evidence_service,
        chapter.id,
        revision.id,
        project.id,
        entity_id=third.id,
        alias_type=EntityAliasType.NICKNAME,
        alias_text="张三",
    )

    # merged / rejected / stale entities must stay out of the suggestions
    merged_source = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    merged_target = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三丰", project_id=project.id
    )
    await merge_service.merge_entities(project.id, USER, merged_source.id, merged_target.id)

    rejected = await _make_entity(entity_service, project.id, "张三")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=rejected.id)
    await review_service.review_entity(rejected.id, USER, decision=ReviewDecision.REJECT, project_id=project.id)

    stale = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    for link in await evidence_service.list_links_by_target(project.id, USER, stale.id):
        await db_ops.update_novel_evidence(
            link.evidence_id, project.id, {"validity_status": EvidenceValidityStatus.STALE}
        )

    before = (await client.get(FORMAL_ENTITIES.format(project_id=project.id))).json()["total"]

    response = await client.get(DUPLICATES.format(project_id=project.id))

    assert response.status_code == 200
    body = response.json()
    pairs = {(item["source_entity_id"], item["target_entity_id"]) for item in body["items"]}
    assert len(pairs) == len(body["items"])  # no repeated pair
    for item in body["items"]:
        assert item["source_entity_id"] != item["target_entity_id"]  # no self match
        assert item["source_entity_id"] < item["target_entity_id"]  # stable order

    names = {
        tuple(sorted((first.id, second.id))),
        tuple(sorted((first.id, third.id))),
        tuple(sorted((second.id, third.id))),
    }
    same_name_pairs = {
        (item["source_entity_id"], item["target_entity_id"]) for item in body["items"] if "same_name" in item["reasons"]
    }
    assert same_name_pairs == {tuple(sorted((first.id, second.id)))}
    alias_pairs = {
        tuple(sorted((item["source_entity_id"], item["target_entity_id"])))
        for item in body["items"]
        if "alias_matches_name" in item["reasons"]
    }
    assert alias_pairs == {
        tuple(sorted((first.id, third.id))),
        tuple(sorted((second.id, third.id))),
    }
    assert pairs == names

    involved = {entity_id for pair in pairs for entity_id in pair}
    assert merged_source.id not in involved
    assert rejected.id not in involved
    assert stale.id not in involved

    limited = (await client.get(DUPLICATES.format(project_id=project.id), params={"limit": 1})).json()
    assert limited["returned"] == 1
    assert limited["truncated"] is True
    assert limited["total"] == 3

    assert (await client.get(DUPLICATES.format(project_id=project.id), params={"limit": 0})).status_code == 400
    # suggestions never mutate knowledge
    after = (await client.get(FORMAL_ENTITIES.format(project_id=project.id))).json()["total"]
    assert after == before


# --------------------------------------------------------------------------- #
# 6. Review log query
# --------------------------------------------------------------------------- #
async def test_review_logs_are_paginated_project_scoped_and_snapshot_based(
    app,
    client,
    db_ops,
    entity_service,
    review_service,
    evidence_service,
    novel_fixture,
):
    _login(app)
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    confirmed = await _make_confirmed_entity(
        entity_service, review_service, evidence_service, chapter.id, revision.id, "张三", project_id=project.id
    )
    rejected = await _make_entity(entity_service, project.id, "李四")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=rejected.id)
    await review_service.review_entity(rejected.id, USER, decision=ReviewDecision.REJECT, project_id=project.id)

    await _make_confirmed_entity(
        entity_service,
        review_service,
        evidence_service,
        novel_fixture["other_chapter_p"].id,
        novel_fixture["other_revision_p"].id,
        "外部人物",
        project_id=novel_fixture["other_project"].id,
    )

    body = (await client.get(REVIEW_LOGS.format(project_id=project.id))).json()
    assert body["total"] == 2
    assert {item["decision"] for item in body["items"]} == {"CONFIRM", "REJECT"}
    first_log = body["items"][0]
    assert first_log["before_snapshot"] is not None
    assert first_log["after_snapshot"] is not None
    assert first_log["reviewed_by"] == USER
    assert first_log["reviewed_at"] is not None

    page = (await client.get(REVIEW_LOGS.format(project_id=project.id), params={"page_size": 1})).json()
    assert page["page_size"] == 1
    assert page["total_pages"] == 2
    assert page["has_next"] is True
    assert page["has_prev"] is False

    by_entity = (await client.get(REVIEW_LOGS.format(project_id=project.id), params={"entity_id": confirmed.id})).json()
    assert by_entity["total"] == 1
    assert by_entity["items"][0]["after_snapshot"]["review_status"] == "CONFIRMED"

    by_decision = (await client.get(REVIEW_LOGS.format(project_id=project.id), params={"decision": "REJECT"})).json()
    assert by_decision["total"] == 1
    assert by_decision["items"][0]["entity_id"] == rejected.id

    by_reviewer = (
        await client.get(REVIEW_LOGS.format(project_id=project.id), params={"reviewer_id": OTHER_USER})
    ).json()
    assert by_reviewer["total"] == 0

    future = (
        await client.get(
            REVIEW_LOGS.format(project_id=project.id),
            params={"reviewed_from": "2999-01-01T00:00:00Z"},
        )
    ).json()
    assert future["total"] == 0

    invalid_range = await client.get(
        REVIEW_LOGS.format(project_id=project.id),
        params={"reviewed_from": "2999-01-02T00:00:00Z", "reviewed_to": "2999-01-01T00:00:00Z"},
    )
    assert invalid_range.status_code == 400

    # the snapshot survives the soft deletion of the reviewed row
    await db_ops.soft_delete_novel_entity(confirmed.id, project.id)
    after_delete = (
        await client.get(REVIEW_LOGS.format(project_id=project.id), params={"entity_id": confirmed.id})
    ).json()
    assert after_delete["total"] == 1
    assert after_delete["items"][0]["after_snapshot"]["name"] == "张三"

    # the audit trail is read-only
    assert (await client.put(REVIEW_LOGS.format(project_id=project.id), json={})).status_code in (404, 405)
    assert (await client.delete(REVIEW_LOGS.format(project_id=project.id))).status_code in (404, 405)


async def test_review_logs_are_hidden_from_other_users(app, client, entity_service, novel_fixture):
    _login(app, OTHER_USER)
    response = await client.get(REVIEW_LOGS.format(project_id=novel_fixture["project"].id))
    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# 7. Rejected candidates are never resurrected by a re-extraction
# --------------------------------------------------------------------------- #
async def test_rejected_entity_is_not_reused_by_a_reextraction(
    novel_session, db_ops, entity_service, review_service, evidence_service, novel_fixture
):
    project, chapter, revision = (
        novel_fixture["project"],
        novel_fixture["chapter"],
        novel_fixture["revision"],
    )
    rejected = await _make_entity(entity_service, project.id, "张三")
    evidence = await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, target_id=rejected.id)
    await review_service.review_entity(rejected.id, USER, decision=ReviewDecision.REJECT, project_id=project.id)

    service = NovelKnowledgeExtractionService(session=novel_session)
    plan_item = PlanEntity(
        key="e1",
        name="张三",
        entity_type=NovelEntityType.CHARACTER,
        description=None,
        confidence=None,
        evidence_keys=["ev1"],
    )
    resolved = await service._resolve_entity_candidate(
        db_ops=db_ops,
        entity_service=entity_service,
        project_id=project.id,
        user_id=USER,
        revision_evidence_ids={evidence.id},
        claimed_entity_ids=set(),
        item=plan_item,
    )
    assert resolved is None

    # a confirmed entity of the same revision is still reused (idempotent rerun)
    confirmed = await _make_entity(entity_service, project.id, "李四")
    confirmed_evidence = await _attach_evidence(
        evidence_service, project.id, chapter.id, revision.id, target_id=confirmed.id
    )
    confirmed = await review_service.review_entity(
        confirmed.id, USER, decision=ReviewDecision.CONFIRM, project_id=project.id
    )
    reused = await service._resolve_entity_candidate(
        db_ops=db_ops,
        entity_service=entity_service,
        project_id=project.id,
        user_id=USER,
        revision_evidence_ids={confirmed_evidence.id},
        claimed_entity_ids=set(),
        item=PlanEntity(
            key="e2",
            name="李四",
            entity_type=NovelEntityType.CHARACTER,
            description=None,
            confidence=None,
            evidence_keys=["ev2"],
        ),
    )
    assert reused is not None
    assert reused.id == confirmed.id
