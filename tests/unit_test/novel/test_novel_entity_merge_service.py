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

"""Service-layer tests for the novel entity merge service (M2.3.4).

Everything runs against real SQLAlchemy models and the M2.3.1/M2.3.4
repositories on the shared in-memory SQLite ``novel_session`` fixture: no
database behaviour is mocked. The service is injected with that session so all
its calls share one transaction-capable session (rollback semantics are asserted
through a savepoint, exactly like the repository tests).
"""

import pytest

from aperag.db.ops import AsyncDatabaseOps
from aperag.exceptions import (
    NovelEntityMergeConflictException,
    NovelEntityNotFoundException,
    NovelEntityTypeMismatchException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    AnalysisSource,
    AssertionState,
    EntityAliasType,
    EvidenceValidityStatus,
    KnowledgeReviewStatus,
    MergeOperationType,
    NovelEntityEvidence,
    NovelEntityType,
    NovelEvidence,
    NovelRelationshipEvidence,
)
from aperag.novel.knowledge_resolution import build_relationship_assertion_key
from aperag.service.novel_entity_alias_service import NovelEntityAliasService
from aperag.service.novel_entity_merge_service import NovelEntityMergeService
from aperag.service.novel_entity_service import NovelEntityService
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_relationship_service import NovelRelationshipService

USER = "user1"
OTHER_USER = "user2"

# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def db_ops(novel_session):
    return AsyncDatabaseOps(novel_session)


@pytest.fixture
def merge_service(novel_session):
    return NovelEntityMergeService(session=novel_session)


@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


@pytest.fixture
def entity_service(novel_session):
    return NovelEntityService(session=novel_session)


@pytest.fixture
def alias_service(novel_session):
    return NovelEntityAliasService(session=novel_session)


@pytest.fixture
def relationship_service(novel_session):
    return NovelRelationshipService(session=novel_session)


async def _make_project(project_service, user_id=USER, title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_entity(
    entity_service,
    project_id,
    name,
    user_id=USER,
    entity_type=NovelEntityType.CHARACTER,
    **values,
):
    return await entity_service.create_entity(project_id, user_id, entity_type=entity_type, name=name, **values)


async def _make_alias(alias_service, project_id, entity_id, alias_text, alias_type=EntityAliasType.ALIAS):
    return await alias_service.create_alias(
        project_id, USER, entity_id=entity_id, alias_type=alias_type, alias_text=alias_text
    )


async def _make_relationship(
    relationship_service, project_id, source_id, target_id, relationship_type="ALLY", **values
):
    return await relationship_service.create_relationship(
        project_id,
        USER,
        relationship_type=relationship_type,
        source_entity_id=source_id,
        target_entity_id=target_id,
        **values,
    )


def _assertion_key(project_id, source_id, target_id, relationship_type="ALLY", story_time=None):
    """Compute the real fingerprint instead of inventing a key format."""
    return build_relationship_assertion_key(
        project_id=project_id,
        source_entity_id=source_id,
        target_entity_id=target_id,
        relationship_type=relationship_type,
        is_directed=True,
        narrative_from_chapter_id=None,
        story_time_start=story_time,
    )


async def _make_evidence(db_ops, project_id, quote_hash):
    """Create a document-level evidence row directly through the repository."""
    return await db_ops.create_novel_evidence(
        NovelEvidence(
            project_id=project_id,
            document_id="doc-1",
            quote_hash=quote_hash,
            analysis_source=AnalysisSource.HUMAN_MANUAL,
        )
    )


async def _link_entity_evidence(db_ops, project_id, entity_id, evidence_id):
    return await db_ops.create_link(
        NovelEntityEvidence(project_id=project_id, entity_id=entity_id, evidence_id=evidence_id)
    )


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #


async def test_merge_entities_marks_source_and_writes_log(merge_service, project_service, entity_service, db_ops):
    project = await _make_project(project_service)
    source = await _make_entity(
        entity_service,
        project.id,
        "Ailin",
        description="The healer",
        attributes={"age": 30, "title": "healer"},
    )
    target = await _make_entity(entity_service, project.id, "Ailin Prime", attributes={"title": "leader"})
    await db_ops.update_novel_entity(source.id, project.id, {"has_current_evidence": True})

    outcome = await merge_service.merge_entities(
        project.id, USER, source.id, target.id, reason="same person, different name"
    )

    assert outcome.already_merged is False
    assert outcome.merge_log.source_entity_id == source.id
    assert outcome.merge_log.target_entity_id == target.id

    stored_source = await entity_service.get_entity(source.id, USER)
    assert stored_source.review_status == KnowledgeReviewStatus.MERGED
    assert stored_source.merged_into_entity_id == target.id
    assert stored_source.gmt_deleted is None
    assert stored_source.name == "Ailin" and stored_source.description == "The healer"
    assert stored_source.attributes == {"age": 30, "title": "healer"}
    assert stored_source.row_version == 2

    stored_target = await entity_service.get_entity(target.id, USER)
    assert stored_target.name == "Ailin Prime"
    assert stored_target.entity_type == NovelEntityType.CHARACTER
    assert stored_target.description == "The healer"
    assert stored_target.attributes == {"title": "leader", "age": 30}
    assert stored_target.has_current_evidence is True
    assert stored_target.merged_into_entity_id is None
    assert stored_target.row_version == 2

    # Merge log: pre-merge source snapshot, post-merge target snapshot.
    log = outcome.merge_log
    assert log.merge_type == MergeOperationType.MANUAL_MERGE
    assert log.reason == "same person, different name"
    assert log.operated_by == USER
    assert log.source_snapshot["review_status"] == "CANDIDATE"
    assert log.source_snapshot["row_version"] == 1
    assert log.source_snapshot["attributes"] == {"age": 30, "title": "healer"}
    assert log.source_snapshot["merged_into_entity_id"] is None
    assert isinstance(log.source_snapshot["gmt_created"], str)
    assert log.target_snapshot["review_status"] == "CANDIDATE"
    assert log.target_snapshot["row_version"] == 2
    assert log.target_snapshot["attributes"] == {"title": "leader", "age": 30}
    assert log.target_snapshot["has_current_evidence"] is True

    assert [entry.id for entry in await merge_service.list_merge_logs(project.id, USER)] == [log.id]
    assert [entry.id for entry in await merge_service.list_merge_logs_by_source(project.id, USER, source.id)] == [
        log.id
    ]
    assert [entry.id for entry in await merge_service.list_merge_logs_by_target(project.id, USER, target.id)] == [
        log.id
    ]


async def test_merge_entities_migrates_aliases_and_keeps_history(
    merge_service, project_service, entity_service, alias_service
):
    project = await _make_project(project_service)
    source = await _make_entity(entity_service, project.id, "Ailin")
    target = await _make_entity(entity_service, project.id, "Ailin Prime")

    target_alias = await _make_alias(alias_service, project.id, target.id, "Queen")
    colliding_alias = await _make_alias(alias_service, project.id, source.id, "Queen")
    migrating_alias = await _make_alias(
        alias_service, project.id, source.id, "Little Ailin", alias_type=EntityAliasType.NICKNAME
    )
    historical_alias = await _make_alias(
        alias_service, project.id, source.id, "Old Name", alias_type=EntityAliasType.FORMER_NAME
    )
    await alias_service.supersede_alias(historical_alias.id, USER, migrating_alias.id)

    outcome = await merge_service.merge_entities(project.id, USER, source.id, target.id)

    assert (outcome.aliases_migrated, outcome.aliases_superseded) == (1, 1)

    stored_migrating = await alias_service.get_alias(migrating_alias.id, USER)
    assert stored_migrating.entity_id == target.id
    assert stored_migrating.state == AssertionState.ACTIVE

    stored_colliding = await alias_service.get_alias(colliding_alias.id, USER)
    assert stored_colliding.entity_id == source.id
    assert stored_colliding.state == AssertionState.SUPERSEDED
    assert stored_colliding.superseded_by_alias_id == target_alias.id

    # History is never re-pointed: ownership and pointer stay as they were.
    stored_historical = await alias_service.get_alias(historical_alias.id, USER)
    assert stored_historical.entity_id == source.id
    assert stored_historical.state == AssertionState.SUPERSEDED
    assert stored_historical.superseded_by_alias_id == migrating_alias.id

    # No duplicate ACTIVE alias: (entity, normalized_alias, alias_type) is unique.
    active_target_aliases = await alias_service.list_aliases(
        project.id, USER, entity_id=target.id, state=AssertionState.ACTIVE
    )
    assert {alias.id for alias in active_target_aliases} == {target_alias.id, migrating_alias.id}
    assert len(await alias_service.list_aliases(project.id, USER, include_deleted=True)) == 4


async def test_merge_entities_migrates_relationships_and_recomputes_keys(
    merge_service, project_service, entity_service, relationship_service, db_ops
):
    project = await _make_project(project_service)
    source = await _make_entity(entity_service, project.id, "Ailin")
    target = await _make_entity(entity_service, project.id, "Ailin Prime")
    bob = await _make_entity(entity_service, project.id, "Bob")

    outgoing = await _make_relationship(relationship_service, project.id, source.id, bob.id, story_time_start="Spring")
    incoming = await _make_relationship(relationship_service, project.id, bob.id, source.id)
    self_link = await _make_relationship(
        relationship_service, project.id, source.id, target.id, relationship_type="ENEMY"
    )
    winner = await _make_relationship(relationship_service, project.id, target.id, bob.id, story_time_start="Winter")
    duplicate = await _make_relationship(relationship_service, project.id, source.id, bob.id, story_time_start="Winter")
    historical = await _make_relationship(
        relationship_service, project.id, source.id, bob.id, story_time_start="Autumn"
    )
    await relationship_service.supersede_relationship(historical.id, USER, outgoing.id)

    evidence = await _make_evidence(db_ops, project.id, "relationship-evidence")
    relationship_link = await db_ops.create_link(
        NovelRelationshipEvidence(project_id=project.id, relationship_id=outgoing.id, evidence_id=evidence.id)
    )

    outcome = await merge_service.merge_entities(project.id, USER, source.id, target.id)

    assert (outcome.relationships_migrated, outcome.relationships_superseded, outcome.relationships_retracted) == (
        2,
        1,
        1,
    )

    stored_outgoing = await relationship_service.get_relationship(outgoing.id, USER)
    assert (stored_outgoing.source_entity_id, stored_outgoing.target_entity_id) == (target.id, bob.id)
    assert stored_outgoing.assertion_key == _assertion_key(project.id, target.id, bob.id, story_time="Spring")
    assert stored_outgoing.story_time_key == "Spring"
    assert stored_outgoing.narrative_from_key == ""
    assert stored_outgoing.state == AssertionState.ACTIVE

    stored_incoming = await relationship_service.get_relationship(incoming.id, USER)
    assert (stored_incoming.source_entity_id, stored_incoming.target_entity_id) == (bob.id, target.id)
    assert stored_incoming.assertion_key == _assertion_key(project.id, bob.id, target.id)

    # A relationship between the two merged entities collapses into a self link.
    stored_self_link = await relationship_service.get_relationship(self_link.id, USER)
    assert stored_self_link.state == AssertionState.RETRACTED
    assert (stored_self_link.source_entity_id, stored_self_link.target_entity_id) == (source.id, target.id)
    assert stored_self_link.assertion_key == _assertion_key(project.id, source.id, target.id, relationship_type="ENEMY")

    # A duplicate ACTIVE assertion hands over to the existing winner.
    stored_duplicate = await relationship_service.get_relationship(duplicate.id, USER)
    assert stored_duplicate.state == AssertionState.SUPERSEDED
    assert stored_duplicate.superseded_by_relationship_id == winner.id
    assert (stored_duplicate.source_entity_id, stored_duplicate.target_entity_id) == (source.id, bob.id)
    assert stored_duplicate.assertion_key == _assertion_key(project.id, source.id, bob.id, story_time="Winter")

    stored_historical = await relationship_service.get_relationship(historical.id, USER)
    assert stored_historical.state == AssertionState.SUPERSEDED
    assert stored_historical.superseded_by_relationship_id == outgoing.id
    assert (stored_historical.source_entity_id, stored_historical.target_entity_id) == (source.id, bob.id)

    # No duplicate ACTIVE assertion key anywhere in the project.
    active_keys = [
        row.assertion_key
        for row in await relationship_service.list_relationships(project.id, USER, state=AssertionState.ACTIVE)
    ]
    assert len(active_keys) == len(set(active_keys))

    # Relationship evidence survives the migration and still points at the assertion.
    links = await db_ops.list_links_by_target(outgoing.id, project.id)
    assert [link.id for link in links] == [relationship_link.id]


async def test_merge_entities_migrates_entity_evidence_links_without_conflict(
    merge_service, project_service, entity_service, db_ops
):
    project = await _make_project(project_service)
    source = await _make_entity(entity_service, project.id, "Ailin")
    target = await _make_entity(entity_service, project.id, "Ailin Prime")
    shared_evidence = await _make_evidence(db_ops, project.id, "shared-evidence")
    moved_evidence = await _make_evidence(db_ops, project.id, "moved-evidence")

    shared_source_link = await _link_entity_evidence(db_ops, project.id, source.id, shared_evidence.id)
    moved_link = await _link_entity_evidence(db_ops, project.id, source.id, moved_evidence.id)
    await _link_entity_evidence(db_ops, project.id, target.id, shared_evidence.id)

    outcome = await merge_service.merge_entities(project.id, USER, source.id, target.id)

    assert (outcome.entity_evidence_migrated, outcome.entity_evidence_kept) == (1, 1)

    source_links = await db_ops.list_links_by_target(source.id, project.id)
    assert [link.id for link in source_links] == [shared_source_link.id]
    target_links = await db_ops.list_links_by_target(target.id, project.id)
    assert {link.evidence_id for link in target_links} == {shared_evidence.id, moved_evidence.id}
    assert (await db_ops.get_link(moved_link.id, project.id)).entity_id == target.id

    # The evidence rows themselves are untouched (no validity / quote change).
    for evidence in (shared_evidence, moved_evidence):
        stored = await db_ops.get_novel_evidence(evidence.id, project.id)
        assert stored.validity_status == EvidenceValidityStatus.VALID
        assert stored.quote_hash == evidence.quote_hash
        assert stored.gmt_deleted is None


# --------------------------------------------------------------------------- #
# Pre-checks
# --------------------------------------------------------------------------- #


async def test_merge_entities_rejects_invalid_requests(
    merge_service, project_service, entity_service, alias_service, db_ops
):
    project = await _make_project(project_service)
    source = await _make_entity(entity_service, project.id, "Ailin")
    target = await _make_entity(entity_service, project.id, "Ailin Prime")
    bob = await _make_entity(entity_service, project.id, "Bob")

    # Same entity.
    with pytest.raises(NovelInvalidOperationException):
        await merge_service.merge_entities(project.id, USER, source.id, source.id)

    # Missing entity (and an entity living in another project).
    with pytest.raises(NovelEntityNotFoundException):
        await merge_service.merge_entities(project.id, USER, source.id, "ne-missing")
    other_project = await _make_project(project_service, title="Other")
    foreign = await _make_entity(entity_service, other_project.id, "Foreign")
    with pytest.raises(NovelEntityNotFoundException):
        await merge_service.merge_entities(project.id, USER, foreign.id, target.id)

    # Project ownership.
    with pytest.raises(NovelProjectNotFoundException):
        await merge_service.merge_entities(project.id, OTHER_USER, source.id, target.id)

    # Different entity types.
    location = await _make_entity(entity_service, project.id, "Ailin Valley", entity_type=NovelEntityType.LOCATION)
    with pytest.raises(NovelEntityTypeMismatchException):
        await merge_service.merge_entities(project.id, USER, source.id, location.id)

    # Invalid merge type.
    with pytest.raises(ValidationException):
        await merge_service.merge_entities(project.id, USER, source.id, target.id, merge_type="MANUAL_MERGE")

    # Soft-deleted source / target look like "not found".
    deleted = await _make_entity(entity_service, project.id, "Deleted")
    await entity_service.delete_entity(deleted.id, USER)
    with pytest.raises(NovelEntityNotFoundException):
        await merge_service.merge_entities(project.id, USER, deleted.id, target.id)
    deleted_target = await _make_entity(entity_service, project.id, "Deleted Target")
    await entity_service.delete_entity(deleted_target.id, USER)
    with pytest.raises(NovelEntityNotFoundException):
        await merge_service.merge_entities(project.id, USER, source.id, deleted_target.id)

    # Source already merged into another target.
    await merge_service.merge_entities(project.id, USER, source.id, target.id)
    with pytest.raises(NovelEntityMergeConflictException):
        await merge_service.merge_entities(project.id, USER, source.id, bob.id)

    # Target already merged (merging into it would build a merge chain).
    with pytest.raises(NovelEntityMergeConflictException):
        await merge_service.merge_entities(project.id, USER, bob.id, source.id)

    # Nothing was written for any rejected request beyond the one real merge.
    logs = await merge_service.list_merge_logs(project.id, USER)
    assert len(logs) == 1
    assert (await entity_service.get_entity(bob.id, USER)).merged_into_entity_id is None
    assert (await entity_service.get_entity(bob.id, USER)).review_status != KnowledgeReviewStatus.MERGED
    assert await alias_service.list_aliases(project.id, USER) == []


async def test_merge_entity_chain_cannot_be_created(merge_service, project_service, entity_service):
    project = await _make_project(project_service)
    first = await _make_entity(entity_service, project.id, "First")
    second = await _make_entity(entity_service, project.id, "Second")
    third = await _make_entity(entity_service, project.id, "Third")

    await merge_service.merge_entities(project.id, USER, first.id, second.id)
    # ``first -> second``: second already absorbed an entity, so merging it again
    # would build the chain ``first -> second -> third``.
    with pytest.raises(NovelEntityMergeConflictException):
        await merge_service.merge_entities(project.id, USER, second.id, third.id)
    # A cycle (second -> first) would point a live entity into a MERGED one.
    with pytest.raises(NovelEntityMergeConflictException):
        await merge_service.merge_entities(project.id, USER, second.id, first.id)

    # Many-into-one fan-in stays allowed: only chains are rejected.
    merged = await merge_service.merge_entities(project.id, USER, third.id, second.id)
    assert merged.already_merged is False
    assert (await entity_service.get_entity(first.id, USER)).merged_into_entity_id == second.id
    assert (await entity_service.get_entity(third.id, USER)).merged_into_entity_id == second.id
    stored_second = await entity_service.get_entity(second.id, USER)
    assert stored_second.merged_into_entity_id is None
    assert stored_second.review_status != KnowledgeReviewStatus.MERGED
    assert len(await merge_service.list_merge_logs(project.id, USER)) == 2


async def test_merge_log_reads_require_project_ownership(merge_service, project_service):
    project = await _make_project(project_service, user_id=OTHER_USER)
    with pytest.raises(NovelProjectNotFoundException):
        await merge_service.list_merge_logs(project.id, USER)
    with pytest.raises(NovelProjectNotFoundException):
        await merge_service.list_merge_logs_by_source(project.id, USER, "ne-anything")
    with pytest.raises(NovelProjectNotFoundException):
        await merge_service.list_merge_logs_by_target(project.id, USER, "ne-anything")


# --------------------------------------------------------------------------- #
# Idempotency
# --------------------------------------------------------------------------- #


async def test_merge_entities_is_idempotent(
    merge_service, project_service, entity_service, alias_service, db_ops, novel_session
):
    project = await _make_project(project_service)
    source = await _make_entity(entity_service, project.id, "Ailin")
    target = await _make_entity(entity_service, project.id, "Ailin Prime")
    third = await _make_entity(entity_service, project.id, "Third")
    alias = await _make_alias(alias_service, project.id, source.id, "Little Ailin")
    evidence = await _make_evidence(db_ops, project.id, "idempotent-evidence")
    await _link_entity_evidence(db_ops, project.id, source.id, evidence.id)

    first = await merge_service.merge_entities(project.id, USER, source.id, target.id)
    assert first.already_merged is False

    replay = await merge_service.merge_entities(project.id, USER, source.id, target.id)
    assert replay.already_merged is True
    assert replay.merge_log.id == first.merge_log.id
    assert replay.stats == {
        "aliases_migrated": 0,
        "aliases_superseded": 0,
        "relationships_migrated": 0,
        "relationships_superseded": 0,
        "relationships_retracted": 0,
        "entity_evidence_migrated": 0,
        "entity_evidence_kept": 0,
    }
    assert len(await merge_service.list_merge_logs(project.id, USER)) == 1
    assert (await entity_service.get_entity(source.id, USER)).row_version == 2
    assert (await entity_service.get_entity(target.id, USER)).row_version == 2
    assert (await alias_service.get_alias(alias.id, USER)).entity_id == target.id
    assert len(await db_ops.list_links_by_target(target.id, project.id)) == 1

    # The same source may not be merged into a different target afterwards.
    with pytest.raises(NovelEntityMergeConflictException):
        await merge_service.merge_entities(project.id, USER, source.id, third.id)


# --------------------------------------------------------------------------- #
# Atomicity
# --------------------------------------------------------------------------- #


async def test_merge_entities_rolls_back_on_failure(
    merge_service,
    project_service,
    entity_service,
    alias_service,
    relationship_service,
    db_ops,
    novel_session,
    monkeypatch,
):
    project = await _make_project(project_service)
    source = await _make_entity(entity_service, project.id, "Ailin")
    target = await _make_entity(entity_service, project.id, "Ailin Prime")
    bob = await _make_entity(entity_service, project.id, "Bob")
    alias = await _make_alias(alias_service, project.id, source.id, "Little Ailin")
    relationship = await _make_relationship(relationship_service, project.id, source.id, bob.id)
    evidence = await _make_evidence(db_ops, project.id, "rollback-evidence")
    link = await _link_entity_evidence(db_ops, project.id, source.id, evidence.id)

    def _explode(*args, **kwargs):
        raise RuntimeError("assertion key failure")

    # Fail *after* the alias migration to make the savepoint rollback observable.
    monkeypatch.setattr("aperag.novel.repositories.build_relationship_assertion_key", _explode)
    with pytest.raises(RuntimeError, match="assertion key failure"):
        async with novel_session.begin_nested():
            await merge_service.merge_entities(project.id, USER, source.id, target.id)

    await novel_session.refresh(alias)
    assert alias.entity_id == source.id
    await novel_session.refresh(relationship)
    assert (relationship.source_entity_id, relationship.target_entity_id) == (source.id, bob.id)
    await novel_session.refresh(source)
    assert source.review_status != KnowledgeReviewStatus.MERGED
    assert source.merged_into_entity_id is None
    await novel_session.refresh(target)
    assert target.row_version == 1
    await novel_session.refresh(link)
    assert link.entity_id == source.id
    assert await merge_service.list_merge_logs(project.id, USER) == []
