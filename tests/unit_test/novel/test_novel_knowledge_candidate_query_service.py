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

"""Repository / Service tests for the novel knowledge candidate query service.

Real services, repositories and models run against the shared in-memory SQLite
``novel_session``; nothing in the query flow is mocked.
"""

import contextlib

import pytest
from sqlalchemy import event

from aperag.db.ops import AsyncDatabaseOps
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelEvidenceNotFoundException,
    NovelProjectNotFoundException,
    NovelRevisionNotFoundException,
    ValidationException,
)
from aperag.novel.diff import sha256_hex
from aperag.novel.knowledge_models import (
    AnalysisSource,
    EntityAliasType,
    EvidenceType,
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

USER = "user1"
OTHER_USER = "user2"
QUOTE = "张三看着李四，沉声道：你便是我的徒弟。"


# --------------------------------------------------------------------------- #
# Fixtures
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
def query_service(novel_session):
    return NovelKnowledgeCandidateQueryService(session=novel_session)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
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


async def _make_alias(alias_service, project_id, entity_id, alias_text):
    return await alias_service.create_alias(
        project_id, USER, entity_id=entity_id, alias_type=EntityAliasType.NICKNAME, alias_text=alias_text
    )


async def _make_relationship(relationship_service, project_id, chapter_id, revision_id, source, target):
    return await relationship_service.create_relationship(
        project_id,
        USER,
        relationship_type="师徒",
        source_entity_id=source.id,
        target_entity_id=target.id,
        narrative_from_chapter_id=chapter_id,
        narrative_from_revision_id=revision_id,
    )


async def _attach_evidence(
    evidence_service,
    project_id,
    chapter_id,
    revision_id,
    *,
    entity_id=None,
    alias_id=None,
    relationship_id=None,
    quote=QUOTE,
    span=None,
    evidence_type=EvidenceType.NARRATION,
):
    kwargs = {}
    if span is not None:
        kwargs["span_start"], kwargs["span_end"] = span
    evidence = await evidence_service.create_evidence(
        project_id,
        USER,
        chapter_id=chapter_id,
        revision_id=revision_id,
        quote=quote,
        evidence_type=evidence_type,
        analysis_source=AnalysisSource.AI_EXTRACTED,
        **kwargs,
    )
    if entity_id is not None:
        await evidence_service.link_entity_evidence(project_id, USER, entity_id=entity_id, evidence_id=evidence.id)
    elif alias_id is not None:
        await evidence_service.link_alias_evidence(project_id, USER, alias_id=alias_id, evidence_id=evidence.id)
    else:
        await evidence_service.link_relationship_evidence(
            project_id, USER, relationship_id=relationship_id, evidence_id=evidence.id
        )
    return evidence


@pytest.fixture
async def world(db_ops, project_service, chapter_service, entity_service, evidence_service):
    """Two projects (same user) with one chapter/revision each, plus fixtures."""
    project = await _make_project(project_service, title="Novel A")
    chapter, revision = await _make_chapter(db_ops, chapter_service, project.id, title="A1")
    other_project = await _make_project(project_service, title="Novel B")
    other_chapter, other_revision = await _make_chapter(db_ops, chapter_service, other_project.id, title="B1")
    return {
        "project": project,
        "chapter": chapter,
        "revision": revision,
        "other_project": other_project,
        "other_chapter": other_chapter,
        "other_revision": other_revision,
    }


@contextlib.contextmanager
def _count_selects(session):
    """Count SELECT statements executed during the block (N+1 probe)."""
    counter = {"selects": 0}

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            counter["selects"] += 1

    sync_engine = session.bind.sync_engine
    event.listen(sync_engine, "before_cursor_execute", _before_cursor_execute)
    try:
        yield counter
    finally:
        event.remove(sync_engine, "before_cursor_execute", _before_cursor_execute)


# --------------------------------------------------------------------------- #
# 1. Entity candidate query
# --------------------------------------------------------------------------- #
async def test_list_entity_candidates(query_service, entity_service, evidence_service, world):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    entity = await _make_entity(entity_service, project.id, "张三")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, entity_id=entity.id)

    result = await query_service.list_entity_candidates(project.id, USER)

    assert result.candidate_type.value == "entity"
    assert result.total == 1
    assert result.page == 1 and result.page_size == 20 and result.total_pages == 1
    assert result.has_next is False and result.has_prev is False
    item = result.items[0]
    assert item.id == entity.id
    assert item.candidate_type == "entity"
    assert item.review_status == "CANDIDATE"
    assert item.name == "张三"
    assert item.entity_type == "CHARACTER"
    assert item.row_version == 1
    assert item.evidence_count == 1


# --------------------------------------------------------------------------- #
# 2. Alias candidate query
# --------------------------------------------------------------------------- #
async def test_list_alias_candidates(query_service, entity_service, alias_service, evidence_service, world):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    entity = await _make_entity(entity_service, project.id, "张三")
    alias = await _make_alias(alias_service, project.id, entity.id, "三哥")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, alias_id=alias.id)

    result = await query_service.list_alias_candidates(project.id, USER)

    assert result.total == 1
    item = result.items[0]
    assert item.candidate_type == "alias"
    assert item.id == alias.id
    assert item.alias_text == "三哥"
    assert item.alias_type == "NICKNAME"
    assert item.entity_id == entity.id
    assert item.entity_name == "张三"
    assert item.state == "ACTIVE"
    assert item.evidence_count == 1


# --------------------------------------------------------------------------- #
# 3. Relationship candidate query
# --------------------------------------------------------------------------- #
async def test_list_relationship_candidates(
    query_service, entity_service, relationship_service, evidence_service, world
):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    relationship = await _make_relationship(relationship_service, project.id, chapter.id, revision.id, source, target)
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, relationship_id=relationship.id)

    result = await query_service.list_relationship_candidates(project.id, USER)

    assert result.total == 1
    item = result.items[0]
    assert item.candidate_type == "relationship"
    assert item.id == relationship.id
    assert item.relationship_type == "师徒"
    assert item.source_entity_name == "张三"
    assert item.target_entity_name == "李四"
    assert item.narrative_from_chapter_id == chapter.id
    assert item.narrative_from_revision_id == revision.id
    assert item.evidence_count == 1


# --------------------------------------------------------------------------- #
# 4. review_status filter
# --------------------------------------------------------------------------- #
async def test_review_status_filter(query_service, entity_service, evidence_service, world):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    pending = await _make_entity(entity_service, project.id, "张三")
    confirmed = await _make_entity(entity_service, project.id, "李四", status=KnowledgeReviewStatus.CONFIRMED)
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, entity_id=pending.id)
    await _attach_evidence(
        evidence_service, project.id, chapter.id, revision.id, entity_id=confirmed.id, quote="李四叩首"
    )

    only_confirmed = await query_service.list_entity_candidates(project.id, USER, review_status="confirmed")
    only_candidate = await query_service.list_entity_candidates(
        project.id, USER, review_status=KnowledgeReviewStatus.CANDIDATE
    )
    everything = await query_service.list_entity_candidates(project.id, USER)

    assert [item.id for item in only_confirmed.items] == [confirmed.id]
    assert [item.id for item in only_candidate.items] == [pending.id]
    assert everything.total == 2

    with pytest.raises(ValidationException):
        await query_service.list_entity_candidates(project.id, USER, review_status="UNKNOWN")


# --------------------------------------------------------------------------- #
# 5/6. Chapter and revision filters
# --------------------------------------------------------------------------- #
async def test_chapter_and_revision_filters(
    db_ops, chapter_service, query_service, entity_service, evidence_service, world
):
    project = world["project"]
    chapter_a, revision_a = world["chapter"], world["revision"]
    chapter_b, revision_b = await _make_chapter(db_ops, chapter_service, project.id, "A2")

    in_a = await _make_entity(entity_service, project.id, "张三")
    in_b = await _make_entity(entity_service, project.id, "李四")
    unreferenced = await _make_entity(entity_service, project.id, "王五")
    await _attach_evidence(evidence_service, project.id, chapter_a.id, revision_a.id, entity_id=in_a.id)
    await _attach_evidence(
        evidence_service, project.id, chapter_b.id, revision_b.id, entity_id=in_b.id, quote="李四叩首"
    )

    by_chapter = await query_service.list_entity_candidates(project.id, USER, chapter_id=chapter_b.id)
    by_revision = await query_service.list_entity_candidates(project.id, USER, revision_id=revision_a.id)
    by_both = await query_service.list_entity_candidates(
        project.id, USER, chapter_id=chapter_a.id, revision_id=revision_a.id
    )

    assert [item.id for item in by_chapter.items] == [in_b.id]
    assert [item.id for item in by_revision.items] == [in_a.id]
    assert [item.id for item in by_both.items] == [in_a.id]
    assert unreferenced.id not in {item.id for item in by_chapter.items + by_revision.items}


# --------------------------------------------------------------------------- #
# 7. Evidence filter
# --------------------------------------------------------------------------- #
async def test_evidence_filter(query_service, entity_service, evidence_service, world):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    first = await _make_entity(entity_service, project.id, "张三")
    second = await _make_entity(entity_service, project.id, "李四")
    evidence_one = await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, entity_id=first.id)
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, entity_id=second.id, quote="李四叩首")

    result = await query_service.list_entity_candidates(project.id, USER, evidence_id=evidence_one.id)

    assert [item.id for item in result.items] == [first.id]
    assert result.items[0].evidence[0].evidence_id == evidence_one.id


# --------------------------------------------------------------------------- #
# 8. Combined filters
# --------------------------------------------------------------------------- #
async def test_combined_filters(query_service, entity_service, evidence_service, relationship_service, world):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    pending = await _make_entity(entity_service, project.id, "张三")
    confirmed = await _make_entity(entity_service, project.id, "李四", status=KnowledgeReviewStatus.CONFIRMED)
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, entity_id=pending.id)
    await _attach_evidence(
        evidence_service, project.id, chapter.id, revision.id, entity_id=confirmed.id, quote="李四叩首"
    )

    result = await query_service.list_entity_candidates(
        project.id,
        USER,
        review_status=KnowledgeReviewStatus.CANDIDATE,
        chapter_id=chapter.id,
        revision_id=revision.id,
    )

    assert [item.id for item in result.items] == [pending.id]


# --------------------------------------------------------------------------- #
# 9. Pagination boundaries
# --------------------------------------------------------------------------- #
async def test_pagination_boundaries(query_service, entity_service, evidence_service, world):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    for index, name in enumerate(["甲", "乙", "丙"]):
        entity = await _make_entity(entity_service, project.id, name)
        await _attach_evidence(
            evidence_service,
            project.id,
            chapter.id,
            revision.id,
            entity_id=entity.id,
            quote=f"证据{index}",
        )

    first_page = await query_service.list_entity_candidates(project.id, USER, page=1, page_size=2)
    second_page = await query_service.list_entity_candidates(project.id, USER, page=2, page_size=2)
    beyond = await query_service.list_entity_candidates(project.id, USER, page=9, page_size=2)

    assert len(first_page.items) == 2
    assert first_page.total == 3 and first_page.total_pages == 2
    assert first_page.has_next is True and first_page.has_prev is False
    assert len(second_page.items) == 1
    assert second_page.has_next is False and second_page.has_prev is True
    assert beyond.items == [] and beyond.total == 3

    for invalid in (
        {"page": 0},
        {"page": -1},
        {"page_size": 0},
        {"page_size": MAX_PAGE_SIZE + 1},
    ):
        with pytest.raises(ValidationException):
            await query_service.list_entity_candidates(project.id, USER, **invalid)


# --------------------------------------------------------------------------- #
# 10. Stable ordering across pages
# --------------------------------------------------------------------------- #
async def test_stable_ordering_across_pages(query_service, entity_service, evidence_service, world):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    created = []
    for index, name in enumerate(["甲", "乙", "丙", "丁"]):
        entity = await _make_entity(entity_service, project.id, name)
        await _attach_evidence(
            evidence_service,
            project.id,
            chapter.id,
            revision.id,
            entity_id=entity.id,
            quote=f"证据{index}",
        )
        created.append(entity)

    collected = []
    for page in range(1, 3):
        result = await query_service.list_entity_candidates(project.id, USER, page=page, page_size=2)
        collected.extend(item.id for item in result.items)

    assert len(collected) == len(set(collected)) == 4
    expected = [entity.id for entity in sorted(created, key=lambda item: (item.gmt_created, item.id))]
    assert collected == expected


# --------------------------------------------------------------------------- #
# 11. Empty result
# --------------------------------------------------------------------------- #
async def test_empty_result(query_service, world):
    result = await query_service.list_entity_candidates(world["project"].id, USER)

    assert result.items == []
    assert result.total == 0
    assert result.total_pages == 1
    assert result.has_next is False and result.has_prev is False


# --------------------------------------------------------------------------- #
# 12. User isolation
# --------------------------------------------------------------------------- #
async def test_user_isolation(query_service, entity_service, world):
    project = world["project"]
    await _make_entity(entity_service, project.id, "张三")

    with pytest.raises(NovelProjectNotFoundException):
        await query_service.list_entity_candidates(project.id, OTHER_USER)
    with pytest.raises(NovelProjectNotFoundException):
        await query_service.list_alias_candidates(project.id, OTHER_USER)
    with pytest.raises(NovelProjectNotFoundException):
        await query_service.list_relationship_candidates(project.id, OTHER_USER)


# --------------------------------------------------------------------------- #
# 13. Project isolation
# --------------------------------------------------------------------------- #
async def test_project_isolation(query_service, entity_service, evidence_service, world):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    other_project, other_chapter, other_revision = (
        world["other_project"],
        world["other_chapter"],
        world["other_revision"],
    )
    local = await _make_entity(entity_service, project.id, "张三")
    foreign = await _make_entity(entity_service, other_project.id, "李四")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, entity_id=local.id)
    await _attach_evidence(
        evidence_service,
        other_project.id,
        other_chapter.id,
        other_revision.id,
        entity_id=foreign.id,
        quote="李四叩首",
    )

    local_result = await query_service.list_entity_candidates(project.id, USER)
    foreign_result = await query_service.list_entity_candidates(other_project.id, USER)

    assert [item.id for item in local_result.items] == [local.id]
    assert [item.id for item in foreign_result.items] == [foreign.id]


# --------------------------------------------------------------------------- #
# 14. Invalid chapter / revision filters
# --------------------------------------------------------------------------- #
async def test_invalid_chapter_and_revision_filters(db_ops, chapter_service, query_service, world):
    project = world["project"]
    other_chapter, other_revision = world["other_chapter"], world["other_revision"]
    _, revision_a = world["chapter"], world["revision"]
    chapter_b, _ = await _make_chapter(db_ops, chapter_service, project.id, "A2")

    with pytest.raises(NovelChapterNotFoundException):
        await query_service.list_entity_candidates(project.id, USER, chapter_id=other_chapter.id)
    with pytest.raises(NovelRevisionNotFoundException):
        await query_service.list_entity_candidates(project.id, USER, revision_id=other_revision.id)
    # A revision that does not belong to the requested chapter is rejected.
    with pytest.raises(NovelRevisionNotFoundException):
        await query_service.list_entity_candidates(project.id, USER, chapter_id=chapter_b.id, revision_id=revision_a.id)
    with pytest.raises(NovelChapterNotFoundException):
        await query_service.list_entity_candidates(project.id, USER, chapter_id="nc-missing")
    with pytest.raises(NovelRevisionNotFoundException):
        await query_service.list_entity_candidates(project.id, USER, revision_id="cr-missing")


# --------------------------------------------------------------------------- #
# 15. Cross-project evidence access is rejected
# --------------------------------------------------------------------------- #
async def test_cross_project_evidence_is_rejected(query_service, evidence_service, world):
    project = world["project"]
    other_project, other_chapter, other_revision = (
        world["other_project"],
        world["other_chapter"],
        world["other_revision"],
    )
    foreign_evidence = await evidence_service.create_evidence(
        other_project.id,
        USER,
        chapter_id=other_chapter.id,
        revision_id=other_revision.id,
        quote="李四叩首",
    )

    for method in (
        query_service.list_entity_candidates,
        query_service.list_alias_candidates,
        query_service.list_relationship_candidates,
    ):
        with pytest.raises(NovelEvidenceNotFoundException):
            await method(project.id, USER, evidence_id=foreign_evidence.id)

    with pytest.raises(NovelEvidenceNotFoundException):
        await query_service.list_entity_candidates(project.id, USER, evidence_id="nev-missing")


# --------------------------------------------------------------------------- #
# 16. No access to an unknown project
# --------------------------------------------------------------------------- #
async def test_unknown_project_is_rejected(query_service):
    with pytest.raises(NovelProjectNotFoundException):
        await query_service.list_entity_candidates("np-missing", USER)
    with pytest.raises(NovelProjectNotFoundException):
        await query_service.list_entity_candidates("np-missing", OTHER_USER)


# --------------------------------------------------------------------------- #
# 17. Evidence summary correctness
# --------------------------------------------------------------------------- #
async def test_evidence_summary(query_service, entity_service, evidence_service, world):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    entity = await _make_entity(entity_service, project.id, "张三")
    evidence = await _attach_evidence(
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        entity_id=entity.id,
        quote="张三看着李四",
        span=(1, 7),
        evidence_type=EvidenceType.DIALOGUE,
    )

    result = await query_service.list_entity_candidates(project.id, USER)
    summary = result.items[0].evidence[0]

    assert summary.evidence_id == evidence.id
    assert summary.chapter_id == chapter.id
    assert summary.chapter_title == chapter.title
    assert summary.revision_id == revision.id
    assert summary.revision_number == revision.revision_number
    assert summary.evidence_type == "DIALOGUE"
    assert summary.analysis_source == "AI_EXTRACTED"
    assert summary.link_type == "SUPPORTS"
    assert summary.quote == "张三看着李四"
    assert (summary.span_start, summary.span_end) == (1, 7)
    assert summary.validity_status == "VALID"
    # The chapter body is never part of the projection.
    assert not hasattr(summary, "content")


# --------------------------------------------------------------------------- #
# 18. No N+1 evidence queries
# --------------------------------------------------------------------------- #
async def test_evidence_summaries_are_batched(
    novel_session, db_ops, chapter_service, query_service, entity_service, evidence_service, world
):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    one = await _make_entity(entity_service, project.id, "甲")
    await _attach_evidence(evidence_service, project.id, chapter.id, revision.id, entity_id=one.id)

    with _count_selects(novel_session) as single:
        await query_service.list_entity_candidates(project.id, USER)

    for index, name in enumerate(["乙", "丙", "丁"]):
        entity = await _make_entity(entity_service, project.id, name)
        await _attach_evidence(
            evidence_service,
            project.id,
            chapter.id,
            revision.id,
            entity_id=entity.id,
            quote=f"补充证据{index}",
        )

    with _count_selects(novel_session) as many:
        await query_service.list_entity_candidates(project.id, USER)

    # Query count is independent of the number of candidates: ownership,
    # count, page, evidence batch.
    assert many["selects"] == single["selects"]


# --------------------------------------------------------------------------- #
# Relationship / alias filters go through their own evidence links
# --------------------------------------------------------------------------- #
async def test_alias_and_relationship_chapter_filters(
    db_ops,
    chapter_service,
    query_service,
    entity_service,
    alias_service,
    relationship_service,
    evidence_service,
    world,
):
    project = world["project"]
    chapter_a, revision_a = world["chapter"], world["revision"]
    chapter_b, revision_b = await _make_chapter(db_ops, chapter_service, project.id, "A2")

    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    alias_in_b = await _make_alias(alias_service, project.id, source.id, "三哥")
    relationship_in_a = await _make_relationship(
        relationship_service, project.id, chapter_a.id, revision_a.id, source, target
    )

    await _attach_evidence(
        evidence_service,
        project.id,
        chapter_b.id,
        revision_b.id,
        alias_id=alias_in_b.id,
        quote="三哥",
    )
    await _attach_evidence(
        evidence_service,
        project.id,
        chapter_a.id,
        revision_a.id,
        relationship_id=relationship_in_a.id,
        quote="你便是我的徒弟",
    )

    aliases = await query_service.list_alias_candidates(project.id, USER, chapter_id=chapter_b.id)
    relationships = await query_service.list_relationship_candidates(project.id, USER, revision_id=revision_a.id)

    assert [item.id for item in aliases.items] == [alias_in_b.id]
    assert [item.id for item in relationships.items] == [relationship_in_a.id]


async def test_alias_and_relationship_evidence_summaries(
    query_service, entity_service, alias_service, relationship_service, evidence_service, world
):
    project, chapter, revision = world["project"], world["chapter"], world["revision"]
    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    alias = await _make_alias(alias_service, project.id, source.id, "三哥")
    relationship = await _make_relationship(relationship_service, project.id, chapter.id, revision.id, source, target)
    alias_evidence = await _attach_evidence(
        evidence_service, project.id, chapter.id, revision.id, alias_id=alias.id, quote="三哥"
    )
    relationship_evidence = await _attach_evidence(
        evidence_service,
        project.id,
        chapter.id,
        revision.id,
        relationship_id=relationship.id,
        quote="你便是我的徒弟",
    )

    alias_result = await query_service.list_alias_candidates(project.id, USER)
    relationship_result = await query_service.list_relationship_candidates(project.id, USER)

    assert alias_result.items[0].evidence[0].evidence_id == alias_evidence.id
    assert relationship_result.items[0].evidence[0].evidence_id == relationship_evidence.id
