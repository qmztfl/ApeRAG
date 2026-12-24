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

"""Service tests for the novel knowledge candidate review service (M2.4.2).

Everything runs through the real review service, the real M2.3 services and the
real SQLAlchemy models/repositories on the shared in-memory SQLite
``novel_session``. Only deliberate fault injection (one repository call) is
mocked; the review flow itself is never mocked.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from aperag.db.ops import AsyncDatabaseOps
from aperag.exceptions import (
    NovelEntityAliasConflictException,
    NovelEntityAliasNotFoundException,
    NovelEntityNotFoundException,
    NovelInvalidOperationException,
    NovelRelationshipNotFoundException,
    NovelReviewConflictException,
    ValidationException,
)
from aperag.novel.diff import sha256_hex
from aperag.novel.knowledge_models import (
    AnalysisSource,
    EntityAliasType,
    EvidenceValidityStatus,
    KnowledgeReviewStatus,
    NovelEntity,
    NovelEntityAlias,
    NovelEntityEvidence,
    NovelEntityType,
    NovelEvidence,
    NovelKnowledgeReviewLog,
    NovelRelationship,
    ReviewLogDecision,
)
from aperag.novel.models import ChapterRevision, RevisionSourceType
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_entity_alias_service import NovelEntityAliasService
from aperag.service.novel_entity_service import NovelEntityService
from aperag.service.novel_evidence_service import NovelEvidenceService
from aperag.service.novel_knowledge_review_service import (
    NovelKnowledgeReviewService,
    ReviewDecision,
)
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_relationship_service import NovelRelationshipService
from aperag.utils.utils import utc_now

USER = "user1"
OTHER_USER = "user2"

BODY = "张三看着李四，沉声道：从今日起，你便是我的徒弟。李四跪下叩首，称张三为师父。"
QUOTE_A = "张三看着李四"
QUOTE_B = "李四跪下叩首"


# --------------------------------------------------------------------------- #
# Fixtures & helpers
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


async def _make_chapter_and_revision(db_ops, chapter_service, project_id, user_id=USER, number=1):
    chapter = await chapter_service.create_chapter(project_id, user_id, title=f"Chapter {number}")
    revision = await db_ops.create_chapter_revision(
        ChapterRevision(
            chapter_id=chapter.id,
            revision_number=1,
            content_hash=sha256_hex(BODY),
            content_path=f"novel/{project_id}/{chapter.id}/body.md",
            content_format="markdown",
            word_count=10,
            source_type=RevisionSourceType.MANUAL,
            created_by=user_id,
        )
    )
    await db_ops.update_novel_chapter(chapter.id, project_id, {"current_revision_id": revision.id})
    return chapter, revision


async def _make_evidence(evidence_service, project_id, chapter_id, revision_id, quote, *, user_id=USER):
    start = BODY.find(quote)
    assert start >= 0
    return await evidence_service.create_evidence(
        project_id,
        user_id,
        chapter_id=chapter_id,
        revision_id=revision_id,
        quote=quote,
        span_start=start,
        span_end=start + len(quote),
        analysis_source=AnalysisSource.AI_EXTRACTED,
    )


async def _make_entity(
    entity_service, project_id, name, *, user_id=USER, review_status=KnowledgeReviewStatus.CANDIDATE
):
    return await entity_service.create_entity(
        project_id,
        user_id,
        entity_type=NovelEntityType.CHARACTER,
        name=name,
        review_status=review_status,
    )


async def _make_alias(
    alias_service,
    project_id,
    entity_id,
    alias_text,
    *,
    alias_type=EntityAliasType.NICKNAME,
    user_id=USER,
):
    return await alias_service.create_alias(
        project_id, user_id, entity_id=entity_id, alias_type=alias_type, alias_text=alias_text
    )


async def _make_relationship(
    relationship_service,
    project_id,
    chapter_id,
    revision_id,
    source_entity_id,
    target_entity_id,
    *,
    user_id=USER,
):
    return await relationship_service.create_relationship(
        project_id,
        user_id,
        relationship_type="师徒",
        source_entity_id=source_entity_id,
        target_entity_id=target_entity_id,
        narrative_from_chapter_id=chapter_id,
        narrative_from_revision_id=revision_id,
    )


async def _refresh(session, model, row_id):
    result = await session.execute(select(model).where(model.id == row_id).execution_options(populate_existing=True))
    return result.scalars().one()


@pytest.fixture
async def context(db_ops, project_service, chapter_service):
    project = await _make_project(project_service)
    chapter, revision = await _make_chapter_and_revision(db_ops, chapter_service, project.id)
    return project, chapter, revision


# --------------------------------------------------------------------------- #
# 1. Entity confirm
# --------------------------------------------------------------------------- #
async def test_confirm_entity_candidate(novel_session, review_service, entity_service, evidence_service, context):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    initial_version = entity.row_version
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)

    reviewed = await review_service.review_entity(
        entity.id, USER, decision=ReviewDecision.CONFIRM, review_note="对白明确"
    )

    assert reviewed.review_status == KnowledgeReviewStatus.CONFIRMED
    assert reviewed.reviewed_by == USER
    assert reviewed.reviewed_at is not None
    assert reviewed.review_note == "对白明确"
    assert reviewed.row_version == initial_version + 1

    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CONFIRMED


# --------------------------------------------------------------------------- #
# 2. Entity reject (kept, never physically deleted)
# --------------------------------------------------------------------------- #
async def test_reject_entity_candidate_keeps_row_and_links(
    novel_session, review_service, entity_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "路人甲")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)

    reviewed = await review_service.review_entity(
        entity.id, USER, decision=ReviewDecision.REJECT, review_note="非主要人物"
    )

    assert reviewed.review_status == KnowledgeReviewStatus.REJECTED
    assert reviewed.review_note == "非主要人物"
    assert reviewed.gmt_deleted is None

    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.gmt_deleted is None
    links = await evidence_service.list_links_by_target(project.id, USER, entity.id)
    assert len(links) == 1


# --------------------------------------------------------------------------- #
# 3. Entity modify-then-confirm
# --------------------------------------------------------------------------- #
async def test_modify_entity_before_confirm(novel_session, review_service, entity_service, evidence_service, context):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    initial_version = entity.row_version
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)

    reviewed = await review_service.review_entity(
        entity.id,
        USER,
        decision="CONFIRM",
        changes={"name": "张三丰", "description": "武当宗师", "confidence": 0.8},
    )

    assert reviewed.name == "张三丰"
    assert reviewed.normalized_name == "张三丰"
    assert reviewed.description == "武当宗师"
    assert float(reviewed.confidence) == pytest.approx(0.8)
    assert reviewed.review_status == KnowledgeReviewStatus.CONFIRMED
    # One single atomic write: only one row_version bump.
    assert reviewed.row_version == initial_version + 1


async def test_entity_change_fields_are_allowlisted(review_service, entity_service, evidence_service, context):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)

    with pytest.raises(ValidationException):
        await review_service.review_entity(entity.id, USER, decision="CONFIRM", changes={"project_id": "np-other"})

    with pytest.raises(ValidationException):
        await review_service.review_entity(entity.id, USER, decision="MAYBE")


# --------------------------------------------------------------------------- #
# 4. Alias confirm (and the entity-first rule)
# --------------------------------------------------------------------------- #
async def test_confirm_alias_after_entity_confirmed(
    review_service, entity_service, alias_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    alias = await _make_alias(alias_service, project.id, entity.id, "三哥")
    initial_alias_version = alias.row_version
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    await evidence_service.link_alias_evidence(project.id, USER, alias_id=alias.id, evidence_id=evidence.id)

    await review_service.review_entity(entity.id, USER, decision="CONFIRM")
    reviewed = await review_service.review_alias(alias.id, USER, decision="CONFIRM")

    assert reviewed.review_status == KnowledgeReviewStatus.CONFIRMED
    assert reviewed.row_version == initial_alias_version + 1


async def test_alias_cannot_be_confirmed_before_its_entity(
    novel_session, review_service, entity_service, alias_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    alias = await _make_alias(alias_service, project.id, entity.id, "三哥")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_alias_evidence(project.id, USER, alias_id=alias.id, evidence_id=evidence.id)

    with pytest.raises(NovelInvalidOperationException) as exc:
        await review_service.review_alias(alias.id, USER, decision="CONFIRM")
    assert exc.value.details["reason"] == "entity_not_confirmed"

    refreshed = await _refresh(novel_session, type(alias), alias.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CANDIDATE


async def test_alias_modification_before_confirm(
    review_service, entity_service, alias_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    alias = await _make_alias(alias_service, project.id, entity.id, "三哥")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    await evidence_service.link_alias_evidence(project.id, USER, alias_id=alias.id, evidence_id=evidence.id)
    await review_service.review_entity(entity.id, USER, decision="CONFIRM")

    reviewed = await review_service.review_alias(
        alias.id, USER, decision="CONFIRM", changes={"alias_text": " 张三哥 ", "alias_type": "TITLE"}
    )

    assert reviewed.alias_text == "张三哥"
    assert reviewed.normalized_alias == "张三哥"
    assert reviewed.alias_type == EntityAliasType.TITLE
    assert reviewed.review_status == KnowledgeReviewStatus.CONFIRMED


# --------------------------------------------------------------------------- #
# 5. Alias unique constraint conflict (session must survive)
# --------------------------------------------------------------------------- #
async def test_alias_unique_conflict_does_not_poison_session(
    novel_session, review_service, entity_service, alias_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    first = await _make_alias(alias_service, project.id, entity.id, "三哥")
    second = await _make_alias(alias_service, project.id, entity.id, "四儿")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    for alias in (first, second):
        await evidence_service.link_alias_evidence(project.id, USER, alias_id=alias.id, evidence_id=evidence.id)
    await review_service.review_entity(entity.id, USER, decision="CONFIRM")

    with pytest.raises(NovelEntityAliasConflictException):
        await review_service.review_alias(second.id, USER, decision="CONFIRM", changes={"alias_text": "三哥"})

    # Neither the text nor the status was partially applied.
    refreshed = await _refresh(novel_session, type(second), second.id)
    assert refreshed.alias_text == "四儿"
    assert refreshed.review_status == KnowledgeReviewStatus.CANDIDATE

    # The session/transaction is still usable: a corrected review succeeds.
    fixed = await review_service.review_alias(second.id, USER, decision="CONFIRM", changes={"alias_text": "四哥"})
    assert fixed.alias_text == "四哥"
    assert fixed.review_status == KnowledgeReviewStatus.CONFIRMED


async def test_reject_alias_does_not_require_confirmed_entity(review_service, entity_service, alias_service, context):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    alias = await _make_alias(alias_service, project.id, entity.id, "三哥")

    reviewed = await review_service.review_alias(alias.id, USER, decision="REJECT")

    assert reviewed.review_status == KnowledgeReviewStatus.REJECTED


# --------------------------------------------------------------------------- #
# 6/7. Relationship confirm and endpoint gating
# --------------------------------------------------------------------------- #
async def test_confirm_relationship_after_both_endpoints_confirmed(
    review_service, entity_service, relationship_service, evidence_service, context
):
    project, chapter, revision = context
    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    relationship = await _make_relationship(
        relationship_service, project.id, chapter.id, revision.id, source.id, target.id
    )
    initial_version = relationship.row_version
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_B)
    await evidence_service.link_relationship_evidence(
        project.id, USER, relationship_id=relationship.id, evidence_id=evidence.id
    )
    for entity in (source, target):
        link_evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
        await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=link_evidence.id)
        await review_service.review_entity(entity.id, USER, decision="CONFIRM")

    reviewed = await review_service.review_relationship(
        relationship.id,
        USER,
        decision="CONFIRM",
        changes={"description": "张三收李四为徒", "confidence": 0.9},
    )

    assert reviewed.review_status == KnowledgeReviewStatus.CONFIRMED
    assert reviewed.description == "张三收李四为徒"
    assert reviewed.row_version == initial_version + 1


async def test_relationship_cannot_be_confirmed_with_unconfirmed_endpoint(
    novel_session, review_service, entity_service, relationship_service, evidence_service, context
):
    project, chapter, revision = context
    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    relationship = await _make_relationship(
        relationship_service, project.id, chapter.id, revision.id, source.id, target.id
    )
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_B)
    await evidence_service.link_relationship_evidence(
        project.id, USER, relationship_id=relationship.id, evidence_id=evidence.id
    )
    source_evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=source.id, evidence_id=source_evidence.id)
    await review_service.review_entity(source.id, USER, decision="CONFIRM")

    with pytest.raises(NovelInvalidOperationException) as exc:
        await review_service.review_relationship(relationship.id, USER, decision="CONFIRM")
    assert exc.value.details["reason"] == "endpoint_not_confirmed"

    refreshed = await _refresh(novel_session, NovelRelationship, relationship.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CANDIDATE


async def test_reject_relationship_does_not_require_confirmed_endpoints(
    review_service, entity_service, relationship_service, context
):
    project, chapter, revision = context
    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    relationship = await _make_relationship(
        relationship_service, project.id, chapter.id, revision.id, source.id, target.id
    )

    reviewed = await review_service.review_relationship(relationship.id, USER, decision="REJECT")

    assert reviewed.review_status == KnowledgeReviewStatus.REJECTED


# --------------------------------------------------------------------------- #
# 8. Evidence missing / STALE / INVALIDATED blocks confirmation
# --------------------------------------------------------------------------- #
async def test_entity_without_evidence_cannot_be_confirmed(novel_session, review_service, entity_service, context):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")

    with pytest.raises(NovelInvalidOperationException) as exc:
        await review_service.review_entity(entity.id, USER, decision="CONFIRM")
    assert exc.value.details["reason"] == "no_valid_evidence"

    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CANDIDATE


@pytest.mark.parametrize("validity_transition", ["stale", "invalidated", "soft_deleted"])
async def test_entity_with_non_valid_evidence_cannot_be_confirmed(
    novel_session,
    review_service,
    entity_service,
    evidence_service,
    context,
    validity_transition,
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)

    if validity_transition == "stale":
        await evidence_service.mark_stale(evidence.id, USER, "body advanced")
    elif validity_transition == "invalidated":
        await evidence_service.invalidate(evidence.id, USER, "wrong quote")
    else:
        await evidence_service.delete_evidence(evidence.id, USER)

    with pytest.raises(NovelInvalidOperationException) as exc:
        await review_service.review_entity(entity.id, USER, decision="CONFIRM")
    assert exc.value.details["reason"] == "no_valid_evidence"

    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CANDIDATE


async def test_relationship_with_stale_evidence_cannot_be_confirmed(
    review_service, entity_service, relationship_service, evidence_service, context
):
    project, chapter, revision = context
    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    relationship = await _make_relationship(
        relationship_service, project.id, chapter.id, revision.id, source.id, target.id
    )
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_B)
    await evidence_service.link_relationship_evidence(
        project.id, USER, relationship_id=relationship.id, evidence_id=evidence.id
    )
    for entity in (source, target):
        entity_evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
        await evidence_service.link_entity_evidence(
            project.id, USER, entity_id=entity.id, evidence_id=entity_evidence.id
        )
        await review_service.review_entity(entity.id, USER, decision="CONFIRM")
    await evidence_service.mark_stale(evidence.id, USER, "body advanced")

    with pytest.raises(NovelInvalidOperationException):
        await review_service.review_relationship(relationship.id, USER, decision="CONFIRM")


# --------------------------------------------------------------------------- #
# 9/10. Illegal transitions and duplicate review
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "current_status,decision",
    [
        (KnowledgeReviewStatus.CONFIRMED, "CONFIRM"),
        (KnowledgeReviewStatus.CONFIRMED, "REJECT"),
        (KnowledgeReviewStatus.REJECTED, "CONFIRM"),
        (KnowledgeReviewStatus.REJECTED, "REJECT"),
        (KnowledgeReviewStatus.MERGED, "CONFIRM"),
        (KnowledgeReviewStatus.MERGED, "REJECT"),
    ],
)
async def test_illegal_entity_review_transitions_raise(
    novel_session, review_service, db_ops, context, current_status, decision
):
    project, chapter, revision = context
    entity = await db_ops.create_novel_entity(
        NovelEntity(
            project_id=project.id,
            entity_type=NovelEntityType.CHARACTER,
            name="张三",
            normalized_name="张三",
            review_status=current_status,
        )
    )

    with pytest.raises(NovelReviewConflictException):
        await review_service.review_entity(entity.id, USER, decision=decision)

    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.review_status == current_status


async def test_duplicate_confirm_is_rejected_and_state_is_stable(
    novel_session, review_service, entity_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)

    first = await review_service.review_entity(entity.id, USER, decision="CONFIRM")
    with pytest.raises(NovelReviewConflictException):
        await review_service.review_entity(entity.id, USER, decision="CONFIRM")

    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CONFIRMED
    assert refreshed.row_version == first.row_version


@pytest.mark.parametrize(
    "status,decision",
    [
        (KnowledgeReviewStatus.CONFIRMED, "CONFIRM"),
        (KnowledgeReviewStatus.REJECTED, "CONFIRM"),
        (KnowledgeReviewStatus.CONFIRMED, "REJECT"),
    ],
)
async def test_illegal_alias_review_transitions_raise(novel_session, review_service, db_ops, context, status, decision):
    project, chapter, revision = context
    entity = await db_ops.create_novel_entity(
        NovelEntity(
            project_id=project.id,
            entity_type=NovelEntityType.CHARACTER,
            name="张三",
            normalized_name="张三",
            review_status=KnowledgeReviewStatus.CONFIRMED,
        )
    )
    alias = await db_ops.create_novel_entity_alias(
        NovelEntityAlias(
            project_id=project.id,
            entity_id=entity.id,
            alias_type=EntityAliasType.NICKNAME,
            alias_text="三哥",
            normalized_alias="三哥",
            review_status=status,
        )
    )

    with pytest.raises(NovelReviewConflictException):
        await review_service.review_alias(alias.id, USER, decision=decision)

    refreshed = await _refresh(novel_session, NovelEntityAlias, alias.id)
    assert refreshed.review_status == status


async def test_duplicate_relationship_confirm_is_rejected(
    novel_session, review_service, entity_service, relationship_service, evidence_service, context
):
    project, chapter, revision = context
    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    relationship = await _make_relationship(
        relationship_service, project.id, chapter.id, revision.id, source.id, target.id
    )
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_B)
    await evidence_service.link_relationship_evidence(
        project.id, USER, relationship_id=relationship.id, evidence_id=evidence.id
    )
    for entity in (source, target):
        entity_evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
        await evidence_service.link_entity_evidence(
            project.id, USER, entity_id=entity.id, evidence_id=entity_evidence.id
        )
        await review_service.review_entity(entity.id, USER, decision="CONFIRM")

    await review_service.review_relationship(relationship.id, USER, decision="CONFIRM")
    with pytest.raises(NovelReviewConflictException):
        await review_service.review_relationship(relationship.id, USER, decision="CONFIRM")

    refreshed = await _refresh(novel_session, NovelRelationship, relationship.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CONFIRMED


# --------------------------------------------------------------------------- #
# 11. Concurrent review (optimistic lock)
# --------------------------------------------------------------------------- #
async def test_concurrent_entity_review_loses_the_compare_and_swap(
    novel_session, review_service, entity_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    snapshot_version = entity.row_version

    first = await review_service.review_entity(
        entity.id, USER, decision="CONFIRM", expected_row_version=snapshot_version
    )
    assert first.row_version == snapshot_version + 1

    # A second reviewer holding the same snapshot loses the CAS.
    with pytest.raises(NovelReviewConflictException) as exc:
        await review_service.review_entity(entity.id, USER, decision="REJECT", expected_row_version=snapshot_version)
    assert exc.value.details["reason"] == "row_version_mismatch"

    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CONFIRMED


# --------------------------------------------------------------------------- #
# 12. Project isolation
# --------------------------------------------------------------------------- #
async def test_review_is_project_isolated(
    novel_session, review_service, db_ops, entity_service, alias_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    alias = await _make_alias(alias_service, project.id, entity.id, "三哥")

    with pytest.raises(NovelEntityNotFoundException):
        await review_service.review_entity(entity.id, OTHER_USER, decision="CONFIRM")
    with pytest.raises(NovelEntityAliasNotFoundException):
        await review_service.review_alias(alias.id, OTHER_USER, decision="CONFIRM")
    with pytest.raises(NovelRelationshipNotFoundException):
        await review_service.review_relationship("nrl-does-not-exist", OTHER_USER, decision="CONFIRM")

    refreshed = await _refresh(novel_session, NovelEntity, entity.id)
    assert refreshed.review_status == KnowledgeReviewStatus.CANDIDATE


# --------------------------------------------------------------------------- #
# 13. Rollback on an unexpected failure
# --------------------------------------------------------------------------- #
async def test_failure_during_review_rolls_back_partial_write(
    novel_session, review_service, entity_service, evidence_service, context, monkeypatch
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    entity_id = entity.id
    initial_version = entity.row_version
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    # Persist the fixture so the rollback below only concerns the review write.
    await novel_session.commit()

    real_review = AsyncDatabaseOps.review_novel_entity_atomic

    async def _write_then_fail(self, **kwargs):
        await real_review(self, **kwargs)
        raise RuntimeError("boom after write")

    monkeypatch.setattr(AsyncDatabaseOps, "review_novel_entity_atomic", _write_then_fail)

    with pytest.raises(RuntimeError):
        await review_service.review_entity(entity_id, USER, decision="CONFIRM")

    await novel_session.rollback()
    refreshed = await _refresh(novel_session, NovelEntity, entity_id)
    assert refreshed.review_status == KnowledgeReviewStatus.CANDIDATE
    assert refreshed.row_version == initial_version


# --------------------------------------------------------------------------- #
# 14. Review-history capability
# --------------------------------------------------------------------------- #
async def test_entity_review_history_is_recorded_on_the_row(
    review_service, entity_service, alias_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    alias = await _make_alias(alias_service, project.id, entity.id, "三哥")
    initial_entity_version = entity.row_version
    initial_alias_version = alias.row_version
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    await evidence_service.link_alias_evidence(project.id, USER, alias_id=alias.id, evidence_id=evidence.id)

    reviewed_entity = await review_service.review_entity(entity.id, USER, decision="CONFIRM", review_note="确认")
    reviewed_alias = await review_service.review_alias(alias.id, USER, decision="CONFIRM")

    # Current schema: the entity row carries reviewer/time/note + row_version.
    assert reviewed_entity.reviewed_by == USER
    assert reviewed_entity.reviewed_at is not None
    assert reviewed_entity.review_note == "确认"
    assert reviewed_entity.row_version == initial_entity_version + 1

    # Aliases have no reviewer columns; only the status/version transition is
    # observable. A full audit trail needs a new table (see the stage report).
    assert reviewed_alias.review_status == KnowledgeReviewStatus.CONFIRMED
    assert reviewed_alias.row_version == initial_alias_version + 1
    assert not hasattr(reviewed_alias, "reviewed_by")


# --------------------------------------------------------------------------- #
# 15. Evidence traceability after modify-then-confirm
# --------------------------------------------------------------------------- #
async def test_modify_then_confirm_keeps_evidence_traceable(
    novel_session, review_service, entity_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    original = {
        "chapter_id": evidence.chapter_id,
        "revision_id": evidence.revision_id,
        "quote": evidence.quote,
        "span_start": evidence.span_start,
        "span_end": evidence.span_end,
        "validity_status": evidence.validity_status,
    }

    await review_service.review_entity(
        entity.id, USER, decision="CONFIRM", changes={"name": "张三丰", "description": "宗师"}
    )

    refreshed = await _refresh(novel_session, NovelEvidence, evidence.id)
    assert refreshed.chapter_id == original["chapter_id"]
    assert refreshed.revision_id == original["revision_id"]
    assert refreshed.quote == original["quote"]
    assert refreshed.span_start == original["span_start"]
    assert refreshed.span_end == original["span_end"]
    assert refreshed.validity_status == original["validity_status"]
    assert BODY[refreshed.span_start : refreshed.span_end] == refreshed.quote

    links = await _refresh_links(novel_session, NovelEntityEvidence, entity.id)
    assert len(links) == 1
    assert links[0].evidence_id == evidence.id


async def _refresh_links(session, model, entity_id):
    result = await session.execute(
        select(model).where(model.entity_id == entity_id).execution_options(populate_existing=True)
    )
    return list(result.scalars().all())


# --------------------------------------------------------------------------- #
# Evidence validity enum guard
# --------------------------------------------------------------------------- #
async def test_evidence_validity_is_untouched_by_reject(
    novel_session, review_service, entity_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)

    await review_service.review_entity(entity.id, USER, decision="REJECT")

    refreshed = await _refresh(novel_session, NovelEvidence, evidence.id)
    assert refreshed.validity_status == EvidenceValidityStatus.VALID
    assert refreshed.gmt_deleted is None


# --------------------------------------------------------------------------- #
# 16. Immutable review log (M2.7.2)
# --------------------------------------------------------------------------- #
async def _logs(novel_session):
    result = await novel_session.execute(
        select(NovelKnowledgeReviewLog).order_by(NovelKnowledgeReviewLog.gmt_created.asc())
    )
    return list(result.scalars().all())


async def test_entity_confirm_writes_review_log(
    novel_session, review_service, entity_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    version_before = entity.row_version
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)

    reviewed = await review_service.review_entity(
        entity.id,
        USER,
        decision="CONFIRM",
        changes={"name": "张三丰", "description": "武当宗师"},
        review_note="对白明确",
    )

    logs = await _logs(novel_session)
    assert len(logs) == 1
    log = logs[0]
    assert log.project_id == project.id
    assert log.entity_id == entity.id
    assert log.alias_id is None and log.relationship_id is None
    assert log.decision == ReviewLogDecision.CONFIRM
    assert log.reviewed_by == USER
    assert log.reviewed_at is not None
    assert log.note == "对白明确"
    assert log.row_version_before == version_before
    assert log.row_version_after == reviewed.row_version == version_before + 1
    # Full before/after snapshots, including the applied field changes.
    assert log.before_snapshot["name"] == "张三"
    assert log.before_snapshot["review_status"] == "CANDIDATE"
    assert log.before_snapshot["row_version"] == version_before
    assert log.after_snapshot["name"] == "张三丰"
    assert log.after_snapshot["description"] == "武当宗师"
    assert log.after_snapshot["review_status"] == "CONFIRMED"
    assert log.after_snapshot["row_version"] == version_before + 1


async def test_entity_reject_writes_review_log(novel_session, review_service, entity_service, context):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "路人甲")

    await review_service.review_entity(entity.id, USER, decision="REJECT", review_note="非主要人物")

    logs = await _logs(novel_session)
    assert len(logs) == 1
    assert logs[0].decision == ReviewLogDecision.REJECT
    assert logs[0].note == "非主要人物"
    assert logs[0].after_snapshot["review_status"] == "REJECTED"


async def test_alias_confirm_and_reject_write_review_logs(
    novel_session, review_service, entity_service, alias_service, evidence_service, context
):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    confirmed_alias = await _make_alias(alias_service, project.id, entity.id, "三哥")
    rejected_alias = await _make_alias(alias_service, project.id, entity.id, "四儿")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    await evidence_service.link_alias_evidence(project.id, USER, alias_id=confirmed_alias.id, evidence_id=evidence.id)
    await review_service.review_entity(entity.id, USER, decision="CONFIRM")

    await review_service.review_alias(confirmed_alias.id, USER, decision="CONFIRM")
    await review_service.review_alias(rejected_alias.id, USER, decision="REJECT")

    logs = await _logs(novel_session)
    # One entity log + two alias logs.
    alias_logs = [log for log in logs if log.alias_id is not None]
    assert {log.alias_id for log in alias_logs} == {confirmed_alias.id, rejected_alias.id}
    assert {log.decision for log in alias_logs} == {ReviewLogDecision.CONFIRM, ReviewLogDecision.REJECT}
    confirm_log = next(log for log in alias_logs if log.alias_id == confirmed_alias.id)
    assert confirm_log.entity_id is None and confirm_log.relationship_id is None
    assert confirm_log.after_snapshot["review_status"] == "CONFIRMED"
    assert confirm_log.row_version_after == confirm_log.row_version_before + 1


async def test_relationship_confirm_and_reject_write_review_logs(
    novel_session, review_service, entity_service, relationship_service, evidence_service, context
):
    project, chapter, revision = context
    source = await _make_entity(entity_service, project.id, "张三")
    target = await _make_entity(entity_service, project.id, "李四")
    confirmed = await _make_relationship(
        relationship_service, project.id, chapter.id, revision.id, source.id, target.id
    )
    rejected = await _make_relationship(relationship_service, project.id, chapter.id, revision.id, target.id, source.id)
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_B)
    await evidence_service.link_relationship_evidence(
        project.id, USER, relationship_id=confirmed.id, evidence_id=evidence.id
    )
    for entity in (source, target):
        entity_evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
        await evidence_service.link_entity_evidence(
            project.id, USER, entity_id=entity.id, evidence_id=entity_evidence.id
        )
        await review_service.review_entity(entity.id, USER, decision="CONFIRM")

    await review_service.review_relationship(confirmed.id, USER, decision="CONFIRM")
    await review_service.review_relationship(rejected.id, USER, decision="REJECT")

    logs = await _logs(novel_session)
    relationship_logs = [log for log in logs if log.relationship_id is not None]
    assert {log.relationship_id for log in relationship_logs} == {confirmed.id, rejected.id}
    assert {log.decision for log in relationship_logs} == {ReviewLogDecision.CONFIRM, ReviewLogDecision.REJECT}


async def test_failed_reviews_write_no_log(novel_session, review_service, entity_service, evidence_service, context):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    version = entity.row_version

    # 1. Evidence gating rejects the confirm before any write.
    with pytest.raises(NovelInvalidOperationException):
        await review_service.review_entity(entity.id, USER, decision="CONFIRM")
    # 2. A losing compare-and-swap is rejected.
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    await review_service.review_entity(entity.id, USER, decision="CONFIRM")
    with pytest.raises(NovelReviewConflictException):
        await review_service.review_entity(entity.id, USER, decision="REJECT", expected_row_version=version)

    logs = await _logs(novel_session)
    assert len(logs) == 1, "only the successful review may log"
    assert logs[0].decision == ReviewLogDecision.CONFIRM


async def test_review_log_is_append_only(novel_session, review_service, entity_service, evidence_service, context):
    project, chapter, revision = context
    entity = await _make_entity(entity_service, project.id, "张三")
    evidence = await _make_evidence(evidence_service, project.id, chapter.id, revision.id, QUOTE_A)
    await evidence_service.link_entity_evidence(project.id, USER, entity_id=entity.id, evidence_id=evidence.id)
    await review_service.review_entity(entity.id, USER, decision="CONFIRM")

    log = (await _logs(novel_session))[0]
    # No soft-delete / update columns: the row cannot be modified in place.
    assert not hasattr(log, "gmt_deleted")
    assert not hasattr(log, "gmt_updated")
    columns = set(NovelKnowledgeReviewLog.__table__.c.keys())
    assert "gmt_deleted" not in columns
    # No business path updates or deletes the log.
    assert not hasattr(AsyncDatabaseOps, "update_novel_review_log")
    assert not hasattr(AsyncDatabaseOps, "delete_novel_review_log")
    assert len(await _logs(novel_session)) == 1


async def test_review_log_check_constraint_requires_exactly_one_target(novel_session, context):
    project, _chapter, _revision = context
    session = novel_session
    invalid_rows = [
        NovelKnowledgeReviewLog(
            project_id=project.id,
            decision=ReviewLogDecision.CONFIRM,
            row_version_before=1,
            row_version_after=2,
            reviewed_at=utc_now(),
        ),
        NovelKnowledgeReviewLog(
            project_id=project.id,
            entity_id="ne-missing",
            alias_id="nea-missing",
            decision=ReviewLogDecision.CONFIRM,
            row_version_before=1,
            row_version_after=2,
            reviewed_at=utc_now(),
        ),
    ]
    for row in invalid_rows:
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                session.add(row)
                await session.flush()
