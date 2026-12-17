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

"""Unit tests for the chapter knowledge extraction pipeline (M2.4.1).

The tests run the real service, the real M2.3 services/repositories and the
real SQLAlchemy models against the shared in-memory SQLite ``novel_session``.
Only the completion model is replaced by a controllable stand-in
(:class:`FakeCompletion`) and, in the transaction test, one service method is
fault-injected -- the extraction business flow itself is never mocked.
"""

import json

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from aperag.db.ops import AsyncDatabaseOps
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelProjectNotFoundException,
    NovelRevisionNotFoundException,
)
from aperag.novel.content_store import NovelContentStore
from aperag.novel.diff import count_words, sha256_hex
from aperag.novel.knowledge_models import (
    AnalysisSource,
    KnowledgeReviewStatus,
    NovelEntity,
    NovelEntityAlias,
    NovelEntityEvidence,
    NovelEvidence,
    NovelRelationship,
)
from aperag.novel.models import ChapterRevision, RevisionSourceType
from aperag.objectstore.local import AsyncLocal, LocalConfig
from aperag.service.novel_chapter_service import NovelChapterService
from aperag.service.novel_evidence_service import NovelEvidenceService
from aperag.service.novel_knowledge_extraction_service import (
    EXTRACTION_ERROR_INVALID_OUTPUT,
    EXTRACTION_ERROR_LLM_CALL,
    EXTRACTION_STATUS_COMPLETED,
    EXTRACTION_STATUS_EMPTY,
    EXTRACTION_STATUS_FAILED,
    NovelKnowledgeExtractionService,
    run_extraction_task_body,
)
from aperag.service.novel_project_service import NovelProjectService

USER = "user1"
OTHER_USER = "user2"

BODY = "张三看着李四，沉声道：“从今日起，你便是我的徒弟。”\n李四跪下叩首，称张三为师父，从此二人以师徒相称。"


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


def _payload(**overrides):
    payload = {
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
    payload.update(overrides)
    return payload


def _json(payload):
    return json.dumps(payload, ensure_ascii=False)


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


def _service(novel_session, content_store, completion):
    return NovelKnowledgeExtractionService(
        session=novel_session, content_store=content_store, completion_service=completion
    )


async def _make_project(project_service, user_id=USER, title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_chapter(chapter_service, project_id, title="第一章", user_id=USER):
    return await chapter_service.create_chapter(project_id, user_id, title=title)


async def _make_revision(db_ops, content_store, chapter, content, *, number=1, base_revision_id=None, user_id=USER):
    """Create a revision row + its content-addressed body, then promote it."""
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
            base_revision_id=base_revision_id,
            created_by=user_id,
        )
    )
    await db_ops.update_novel_chapter(chapter.id, chapter.project_id, {"current_revision_id": revision.id})
    return revision


async def _count(session, model):
    return await session.scalar(select(func.count()).select_from(model))


async def _rows(session, model):
    return list((await session.execute(select(model))).scalars().all())


async def _setup_chapter(db_ops, content_store, project_service, chapter_service, content=BODY):
    project = await _make_project(project_service)
    chapter = await _make_chapter(chapter_service, project.id)
    revision = await _make_revision(db_ops, content_store, chapter, content)
    return project, chapter, revision


# --------------------------------------------------------------------------- #
# 1. Happy path
# --------------------------------------------------------------------------- #
async def test_extract_chapter_knowledge_persists_candidates(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    completion = FakeCompletion(_json(_payload()))
    service = _service(novel_session, content_store, completion)

    execution = await service.extract_chapter_knowledge(project.id, chapter.id, revision.id, USER)

    assert execution.status == EXTRACTION_STATUS_COMPLETED
    assert execution.evidence_created == 2
    assert execution.entities_created == 2
    assert execution.aliases_created == 1
    assert execution.relationships_created == 1
    # 2 entity links + 1 alias link + 1 relationship link
    assert execution.evidence_links == 4
    assert execution.to_dict()["success"] is True

    entities = await _rows(novel_session, NovelEntity)
    assert {entity.name for entity in entities} == {"张三", "李四"}
    assert all(entity.review_status == KnowledgeReviewStatus.CANDIDATE for entity in entities)
    assert all(entity.analysis_source == AnalysisSource.AI_EXTRACTED for entity in entities)

    aliases = await _rows(novel_session, NovelEntityAlias)
    assert [alias.alias_text for alias in aliases] == ["四儿"]

    relationships = await _rows(novel_session, NovelRelationship)
    assert len(relationships) == 1
    assert relationships[0].relationship_type == "师徒"
    assert relationships[0].narrative_from_chapter_id == chapter.id
    assert relationships[0].narrative_from_revision_id == revision.id
    assert relationships[0].review_status == KnowledgeReviewStatus.CANDIDATE

    evidence = await _rows(novel_session, NovelEvidence)
    assert len(evidence) == 2
    assert {item.revision_id for item in evidence} == {revision.id}
    assert {item.chapter_id for item in evidence} == {chapter.id}
    assert all(item.analysis_run_id == execution.analysis_run_id for item in evidence)
    # The span is derived from the real body, never from the model.
    for item in evidence:
        assert BODY[item.span_start : item.span_end] == item.quote

    entity_links = await _rows(novel_session, NovelEntityEvidence)
    assert len(entity_links) == 2


# --------------------------------------------------------------------------- #
# 2. Empty chapter
# --------------------------------------------------------------------------- #
async def test_empty_chapter_returns_empty_without_calling_llm(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(
        db_ops, content_store, project_service, chapter_service, content="   \n\t  "
    )
    completion = FakeCompletion(_json(_payload()))
    service = _service(novel_session, content_store, completion)

    execution = await service.extract_chapter_knowledge(project.id, chapter.id, revision.id, USER)

    assert execution.status == EXTRACTION_STATUS_EMPTY
    assert execution.to_dict()["success"] is False
    assert completion.prompts == []
    assert await _count(novel_session, NovelEvidence) == 0
    assert await _count(novel_session, NovelEntity) == 0


# --------------------------------------------------------------------------- #
# 3. Invalid revision
# --------------------------------------------------------------------------- #
async def test_invalid_revision_is_rejected(novel_session, db_ops, content_store, project_service, chapter_service):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    other_chapter = await _make_chapter(chapter_service, project.id, title="第二章")
    other_revision = await _make_revision(db_ops, content_store, other_chapter, BODY, number=1)

    service = _service(novel_session, content_store, FakeCompletion(_json(_payload())))

    with pytest.raises(NovelRevisionNotFoundException):
        await service.extract_chapter_knowledge(project.id, chapter.id, other_revision.id, USER)

    with pytest.raises(NovelRevisionNotFoundException):
        await service.extract_chapter_knowledge(project.id, chapter.id, "cr-does-not-exist", USER)

    assert await _count(novel_session, NovelEvidence) == 0


# --------------------------------------------------------------------------- #
# 4. Project ownership
# --------------------------------------------------------------------------- #
async def test_project_ownership_is_enforced(novel_session, db_ops, content_store, project_service, chapter_service):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json(_payload())))

    with pytest.raises(NovelProjectNotFoundException):
        await service.extract_chapter_knowledge(project.id, chapter.id, revision.id, OTHER_USER)

    assert await _count(novel_session, NovelEntity) == 0


async def test_chapter_of_another_project_is_rejected(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    other_project = await _make_project(project_service, title="Other")
    service = _service(novel_session, content_store, FakeCompletion(_json(_payload())))

    with pytest.raises(NovelChapterNotFoundException):
        await service.extract_chapter_knowledge(other_project.id, chapter.id, revision.id, USER)


# --------------------------------------------------------------------------- #
# 5. LLM output format errors
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "raw",
    [
        "这不是 JSON",
        _json({"entities": [], "aliases": []}),  # missing required arrays
        _json(_payload(entities=[{"key": "e1", "name": "张三"}])),  # wrong shape
        _json(_payload(evidence=[{"key": "ev1", "quote": "张三看着李四"}], entities=[])),
    ],
)
async def test_invalid_llm_output_is_rejected_without_writes(
    novel_session, db_ops, content_store, project_service, chapter_service, raw
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(raw))

    execution = await service.extract_chapter_knowledge(project.id, chapter.id, revision.id, USER)

    assert execution.status == EXTRACTION_STATUS_FAILED
    assert execution.error_code == EXTRACTION_ERROR_INVALID_OUTPUT
    assert execution.error
    assert await _count(novel_session, NovelEvidence) == 0
    assert await _count(novel_session, NovelEntity) == 0


# --------------------------------------------------------------------------- #
# 6. Evidence quote must exist in the body
# --------------------------------------------------------------------------- #
async def test_evidence_quote_must_occur_in_chapter_body(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    payload = _payload(
        evidence=[
            {"key": "ev1", "quote": "张三看着李四"},
            {"key": "ev2", "quote": "正文中根本不存在的句子"},
        ]
    )
    service = _service(novel_session, content_store, FakeCompletion(_json(payload)))

    execution = await service.extract_chapter_knowledge(project.id, chapter.id, revision.id, USER)

    assert execution.status == EXTRACTION_STATUS_FAILED
    assert execution.error_code == EXTRACTION_ERROR_INVALID_OUTPUT
    assert "does not occur" in execution.error
    assert await _count(novel_session, NovelEvidence) == 0
    assert await _count(novel_session, NovelEntity) == 0


# --------------------------------------------------------------------------- #
# 7. Invalid relationships
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "relationship",
    [
        # Unknown endpoint.
        {
            "key": "r1",
            "source_entity_key": "e1",
            "target_entity_key": "e999",
            "relationship_type": "师徒",
            "evidence_keys": ["ev2"],
        },
        # Self relationship.
        {
            "key": "r1",
            "source_entity_key": "e1",
            "target_entity_key": "e1",
            "relationship_type": "师徒",
            "evidence_keys": ["ev2"],
        },
        # No evidence: a relation must never be persisted without textual support.
        {
            "key": "r1",
            "source_entity_key": "e1",
            "target_entity_key": "e2",
            "relationship_type": "师徒",
            "evidence_keys": [],
        },
        # Unknown evidence reference.
        {
            "key": "r1",
            "source_entity_key": "e1",
            "target_entity_key": "e2",
            "relationship_type": "师徒",
            "evidence_keys": ["ev-missing"],
        },
    ],
)
async def test_invalid_relationship_is_rejected_without_writes(
    novel_session, db_ops, content_store, project_service, chapter_service, relationship
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json(_payload(relationships=[relationship]))))

    execution = await service.extract_chapter_knowledge(project.id, chapter.id, revision.id, USER)

    assert execution.status == EXTRACTION_STATUS_FAILED
    assert execution.error_code == EXTRACTION_ERROR_INVALID_OUTPUT
    assert await _count(novel_session, NovelRelationship) == 0
    assert await _count(novel_session, NovelEvidence) == 0
    assert await _count(novel_session, NovelEntity) == 0


# --------------------------------------------------------------------------- #
# 8. Repeated execution is idempotent
# --------------------------------------------------------------------------- #
async def test_repeated_execution_is_idempotent(novel_session, db_ops, content_store, project_service, chapter_service):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(_json(_payload())))

    first = await service.extract_chapter_knowledge(project.id, chapter.id, revision.id, USER)
    assert first.status == EXTRACTION_STATUS_COMPLETED
    first_counts = {
        model.__name__: await _count(novel_session, model)
        for model in (NovelEvidence, NovelEntity, NovelEntityAlias, NovelRelationship)
    }

    second = await service.extract_chapter_knowledge(project.id, chapter.id, revision.id, USER)

    assert second.status == EXTRACTION_STATUS_COMPLETED
    assert second.evidence_created == 0 and second.evidence_reused == 2
    assert second.entities_created == 0 and second.entities_reused == 2
    assert second.aliases_created == 0 and second.aliases_reused == 1
    assert second.relationships_created == 0 and second.relationships_reused == 1
    second_counts = {
        model.__name__: await _count(novel_session, model)
        for model in (NovelEvidence, NovelEntity, NovelEntityAlias, NovelRelationship)
    }
    assert second_counts == first_counts


# --------------------------------------------------------------------------- #
# 9. Different revisions stay isolated
# --------------------------------------------------------------------------- #
async def test_extraction_results_of_different_revisions_are_isolated(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, rev1 = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    rev2 = await _make_revision(db_ops, content_store, chapter, BODY, number=2, base_revision_id=rev1.id)
    service = _service(novel_session, content_store, FakeCompletion(_json(_payload())))

    await service.extract_chapter_knowledge(project.id, chapter.id, rev1.id, USER)
    await service.extract_chapter_knowledge(project.id, chapter.id, rev2.id, USER)

    evidence = await _rows(novel_session, NovelEvidence)
    rev1_evidence = {item.id for item in evidence if item.revision_id == rev1.id}
    rev2_evidence = {item.id for item in evidence if item.revision_id == rev2.id}
    assert len(rev1_evidence) == 2
    assert len(rev2_evidence) == 2
    assert rev1_evidence.isdisjoint(rev2_evidence)

    # A second revision does not adopt the first revision's entities: each
    # revision gets its own candidate rows, and no entity is shared.
    entities = await _rows(novel_session, NovelEntity)
    assert len(entities) == 4

    evidence_by_id = {item.id: item for item in evidence}
    links = await _rows(novel_session, NovelEntityEvidence)
    for entity in entities:
        linked_revisions = {
            evidence_by_id[link.evidence_id].revision_id for link in links if link.entity_id == entity.id
        }
        assert len(linked_revisions) == 1, "an entity must be anchored to one revision only"


# --------------------------------------------------------------------------- #
# 10. LLM call failure
# --------------------------------------------------------------------------- #
async def test_llm_call_failure_is_reported_as_failed_execution(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    service = _service(novel_session, content_store, FakeCompletion(error=RuntimeError("provider down")))

    execution = await service.extract_chapter_knowledge(project.id, chapter.id, revision.id, USER)

    assert execution.status == EXTRACTION_STATUS_FAILED
    assert execution.error_code == EXTRACTION_ERROR_LLM_CALL
    assert "provider down" in execution.error
    assert execution.to_dict()["success"] is False
    assert await _count(novel_session, NovelEvidence) == 0
    assert await _count(novel_session, NovelEntity) == 0


# --------------------------------------------------------------------------- #
# 11. Database transaction failure
# --------------------------------------------------------------------------- #
async def test_database_failure_is_propagated_and_rolled_back(
    novel_session, db_ops, content_store, project_service, chapter_service, monkeypatch
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)
    # Commit the fixture rows so the rollback below only concerns extraction.
    await novel_session.commit()

    async def _boom(self, *args, **kwargs):
        raise IntegrityError("INSERT INTO novel_evidence", {}, Exception("disk full"))

    monkeypatch.setattr(NovelEvidenceService, "create_evidence", _boom)

    rollback_calls = []
    original_rollback = novel_session.rollback

    async def _tracked_rollback():
        rollback_calls.append(True)
        return await original_rollback()

    monkeypatch.setattr(novel_session, "rollback", _tracked_rollback)

    with pytest.raises(IntegrityError):
        await run_extraction_task_body(
            novel_session,
            project_id=project.id,
            chapter_id=chapter.id,
            revision_id=revision.id,
            user_id=USER,
            content_store=content_store,
            completion_service=FakeCompletion(_json(_payload())),
        )

    # The write failed at the first persistence step, the task body rolled the
    # transaction back and re-raised instead of reporting a successful run.
    assert rollback_calls == [True]
    assert await _count(novel_session, NovelEvidence) == 0
    assert await _count(novel_session, NovelEntity) == 0
    assert await _count(novel_session, NovelEntityAlias) == 0
    # The pre-existing chapter rows survive.
    assert await novel_session.scalar(select(func.count()).select_from(ChapterRevision)) == 1


# --------------------------------------------------------------------------- #
# 12. Task-level failure state
# --------------------------------------------------------------------------- #
async def test_task_body_reports_failed_state_without_writing(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)

    payload = await run_extraction_task_body(
        novel_session,
        project_id=project.id,
        chapter_id=chapter.id,
        revision_id=revision.id,
        user_id=USER,
        content_store=content_store,
        completion_service=FakeCompletion(error=RuntimeError("model unavailable")),
    )

    assert payload["status"] == EXTRACTION_STATUS_FAILED
    assert payload["success"] is False
    assert payload["error_code"] == EXTRACTION_ERROR_LLM_CALL
    assert "model unavailable" in payload["error"]
    assert payload["analysis_run_id"]
    assert await _count(novel_session, NovelEvidence) == 0
    assert await _count(novel_session, NovelEntity) == 0


async def test_task_body_commits_successful_extraction(
    novel_session, db_ops, content_store, project_service, chapter_service
):
    project, chapter, revision = await _setup_chapter(db_ops, content_store, project_service, chapter_service)

    payload = await run_extraction_task_body(
        novel_session,
        project_id=project.id,
        chapter_id=chapter.id,
        revision_id=revision.id,
        user_id=USER,
        content_store=content_store,
        completion_service=FakeCompletion(_json(_payload())),
    )

    assert payload["status"] == EXTRACTION_STATUS_COMPLETED
    assert payload["success"] is True
    assert await _count(novel_session, NovelEntity) == 2
