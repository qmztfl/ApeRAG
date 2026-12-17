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

"""Repository behaviour tests for the novel knowledge domain (M2.3.1)."""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from aperag.db.models import Base
from aperag.db.ops import AsyncDatabaseOps
from aperag.novel import knowledge_models as km
from aperag.novel.knowledge_resolution import build_relationship_assertion_key
from aperag.novel.models import ChapterRevision, NovelChapter, NovelProject, RevisionSourceType
from aperag.novel.repositories import (
    ENTITY_MERGE_ALREADY_MERGED,
    ENTITY_MERGE_INVALID_STATE,
    ENTITY_MERGE_MERGED,
    ENTITY_MERGE_NOT_FOUND,
    ENTITY_MERGE_SELF_MERGE,
)
from aperag.utils.utils import utc_now


@pytest.fixture
def repo(novel_session):
    return AsyncDatabaseOps(novel_session)


async def _make_project(repo, title="Novel"):
    return await repo.create_novel_project(NovelProject(user_id="repo-user", title=title))


async def _make_entity(repo, project_id, name="Alice", normalized_name="alice", **values):
    return await repo.create_novel_entity(
        km.NovelEntity(
            project_id=project_id,
            entity_type=km.NovelEntityType.CHARACTER,
            name=name,
            normalized_name=normalized_name,
            **values,
        )
    )


async def _make_alias(repo, project_id, entity_id, alias_text, normalized_alias):
    return await repo.create_novel_entity_alias(
        km.NovelEntityAlias(
            project_id=project_id,
            entity_id=entity_id,
            alias_type=km.EntityAliasType.ALIAS,
            alias_text=alias_text,
            normalized_alias=normalized_alias,
        )
    )


def _assertion_key(project_id, source_id, target_id, relationship_type="ALLY", story_time=None):
    """Compute the real fingerprint so the tests never invent a key format."""
    return build_relationship_assertion_key(
        project_id=project_id,
        source_entity_id=source_id,
        target_entity_id=target_id,
        relationship_type=relationship_type,
        is_directed=True,
        narrative_from_chapter_id=None,
        story_time_start=story_time,
    )


async def _make_chapter_and_revision(repo, project_id, revision_number=1, base_revision_id=None):
    chapter = await repo.create_novel_chapter(
        NovelChapter(project_id=project_id, chapter_number=revision_number, title=f"Chapter {revision_number}")
    )
    revision = await repo.create_chapter_revision(
        ChapterRevision(
            chapter_id=chapter.id,
            revision_number=revision_number,
            content_hash=f"hash-{chapter.id}-{revision_number}",
            content_path=f"novel/{project_id}/{chapter.id}/{revision_number}.md",
            content_format="markdown",
            word_count=10,
            source_type=RevisionSourceType.MANUAL,
            base_revision_id=base_revision_id,
        )
    )
    return chapter, revision


async def _make_revision(repo, chapter_id, revision_number, base_revision_id=None):
    return await repo.create_chapter_revision(
        ChapterRevision(
            chapter_id=chapter_id,
            revision_number=revision_number,
            content_hash=f"hash-{chapter_id}-{revision_number}",
            content_path=f"chapter/{chapter_id}/{revision_number}.md",
            content_format="markdown",
            word_count=10,
            source_type=RevisionSourceType.MANUAL,
            base_revision_id=base_revision_id,
        )
    )


async def _make_evidence(repo, project_id, *, chapter=None, revision=None, document_id="doc-1", quote_hash=None):
    return await repo.create_novel_evidence(
        km.NovelEvidence(
            project_id=project_id,
            chapter_id=chapter.id if chapter else None,
            revision_id=revision.id if revision else None,
            document_id=document_id,
            quote_hash=quote_hash or f"hash-{project_id}-{revision.id if revision else document_id}",
            analysis_source=km.AnalysisSource.HUMAN_MANUAL,
        )
    )


def _make_relationship(repo, project_id, source_id, target_id, assertion_key, **values):
    return km.NovelRelationship(
        project_id=project_id,
        relationship_type="ALLY",
        source_entity_id=source_id,
        target_entity_id=target_id,
        assertion_key=assertion_key,
        **values,
    )


async def test_sqlite_foreign_keys_are_enabled(novel_session):
    assert await novel_session.scalar(text("PRAGMA foreign_keys")) == 1


async def test_entity_repository_scopes_queries_and_keeps_same_names(repo):
    first_project = await _make_project(repo, "First")
    second_project = await _make_project(repo, "Second")
    alice_a = await _make_entity(repo, first_project.id)
    alice_b = await _make_entity(repo, first_project.id)
    _alice_other_project = await _make_entity(repo, second_project.id)

    assert alice_a.id != alice_b.id
    assert (await repo.get_novel_entity_by_project(alice_a.id, first_project.id)).id == alice_a.id
    assert await repo.get_novel_entity_by_project(alice_a.id, second_project.id) is None
    assert {row.id for row in await repo.list_novel_entities(first_project.id)} == {alice_a.id, alice_b.id}
    assert {row.id for row in await repo.list_novel_entities_by_normalized_name(first_project.id, "alice")} == {
        alice_a.id,
        alice_b.id,
    }
    assert len(await repo.list_novel_entities_by_type(first_project.id, km.NovelEntityType.CHARACTER)) == 2
    assert (
        len(await repo.list_novel_entities_by_review_status(first_project.id, km.KnowledgeReviewStatus.CANDIDATE)) == 2
    )

    updated = await repo.update_novel_entity(alice_a.id, first_project.id, {"description": "Updated"})
    assert updated.description == "Updated"
    assert await repo.soft_delete_novel_entity(alice_a.id, first_project.id) is True
    assert await repo.get_novel_entity(alice_a.id, first_project.id) is None
    assert await repo.soft_delete_novel_entity(alice_a.id, first_project.id) is False


async def test_alias_active_unique_and_superseded_history(repo):
    project = await _make_project(repo)
    entity = await _make_entity(repo, project.id)
    old = await repo.create_novel_entity_alias(
        km.NovelEntityAlias(
            project_id=project.id,
            entity_id=entity.id,
            alias_type=km.EntityAliasType.ALIAS,
            alias_text="The Fox",
            normalized_alias="fox",
        )
    )
    duplicate = km.NovelEntityAlias(
        project_id=project.id,
        entity_id=entity.id,
        alias_type=km.EntityAliasType.ALIAS,
        alias_text="Fox",
        normalized_alias="fox",
    )
    with pytest.raises(IntegrityError):
        async with repo._session.begin_nested():
            await repo.create_novel_entity_alias(duplicate)

    replacement = await repo.create_novel_entity_alias(
        km.NovelEntityAlias(
            project_id=project.id,
            entity_id=entity.id,
            alias_type=km.EntityAliasType.ALIAS,
            alias_text="The Vixen",
            normalized_alias="vixen",
        )
    )
    superseded = await repo.supersede_novel_entity_alias(
        old.id, project.id, replacement.id, narrative_to_chapter_id=None, narrative_to_revision_id=None
    )
    assert superseded.state == km.AssertionState.SUPERSEDED
    assert superseded.superseded_by_alias_id == replacement.id
    assert [row.id for row in await repo.list_novel_entity_aliases(project.id, state=km.AssertionState.SUPERSEDED)] == [
        old.id
    ]
    assert [row.id for row in await repo.find_active_aliases_by_normalized_name(project.id, "vixen")] == [
        replacement.id
    ]
    assert await repo.soft_delete_novel_entity_alias(old.id, project.id)
    assert await repo.get_novel_entity_alias(old.id, project.id) is None


async def test_relationship_assertion_idempotency_and_story_time(repo):
    project = await _make_project(repo)
    alice = await _make_entity(repo, project.id, "Alice", "alice")
    bob = await _make_entity(repo, project.id, "Bob", "bob")
    first = await repo.create_relationship_superseding_atomic(
        _make_relationship(repo, project.id, alice.id, bob.id, "key-spring", story_time_start="Spring")
    )
    repeated = await repo.create_relationship_superseding_atomic(
        _make_relationship(repo, project.id, alice.id, bob.id, "key-spring", story_time_start="Spring")
    )
    winter = await repo.create_relationship_superseding_atomic(
        _make_relationship(repo, project.id, alice.id, bob.id, "key-winter", story_time_start="Winter")
    )

    assert repeated.id == first.id
    assert winter.id != first.id
    assert len(await repo.list_relationships_by_entity(project.id, alice.id, active_only=True)) == 2
    assert (await repo.get_active_relationship_by_assertion_key(project.id, "key-spring")).id == first.id
    assert await repo.get_novel_relationship(first.id, "another-project") is None


async def test_relationship_supersede_is_atomic_and_preserves_history(repo, novel_session):
    project = await _make_project(repo)
    alice = await _make_entity(repo, project.id, "Alice", "alice")
    bob = await _make_entity(repo, project.id, "Bob", "bob")
    old = await repo.create_relationship_superseding_atomic(
        _make_relationship(repo, project.id, alice.id, bob.id, "old-key")
    )

    # A failed new row rolls back the predecessor update within the savepoint.
    invalid = _make_relationship(repo, project.id, alice.id, "ne-missing", "new-key")
    with pytest.raises(IntegrityError):
        await repo.create_relationship_superseding_atomic(invalid, old.id)
    assert (await repo.get_novel_relationship(old.id, project.id)).state == km.AssertionState.ACTIVE

    new = await repo.create_relationship_superseding_atomic(
        _make_relationship(repo, project.id, alice.id, bob.id, "new-key"),
        old.id,
    )
    stored_old = await repo.get_novel_relationship(old.id, project.id)
    assert stored_old.state == km.AssertionState.SUPERSEDED
    assert stored_old.superseded_by_relationship_id == new.id
    assert await repo.soft_delete_novel_relationship(old.id, project.id)
    # Soft delete keeps the historical record queryable when explicitly requested.
    history = await repo.list_novel_relationships(project.id, include_deleted=True)
    assert {row.id for row in history} == {old.id, new.id}


async def test_evidence_anchor_types_and_validity_transitions(repo):
    project = await _make_project(repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    span = await _make_evidence(repo, project.id, chapter=chapter, revision=revision, document_id=None)
    version_quote = await _make_evidence(
        repo, project.id, chapter=chapter, revision=revision, document_id=None, quote_hash="quote-version"
    )
    document_quote = await _make_evidence(repo, project.id, document_id="doc-level", quote_hash="quote-document")
    assert {span.id, version_quote.id} == {
        row.id for row in await repo.list_evidence_by_revision(project.id, revision.id)
    }
    # ``list_evidence_by_chapter`` orders by (gmt_created, id). The platform clock
    # can give two back-to-back inserts the same timestamp (the id then breaks the
    # tie arbitrarily), so the assertion must not depend on insertion order.
    assert {row.id for row in await repo.list_evidence_by_chapter(project.id, chapter.id)} == {
        span.id,
        version_quote.id,
    }
    assert [row.id for row in await repo.list_evidence_by_document(project.id, "doc-level")] == [document_quote.id]

    assert await repo.mark_evidence_stale(span.id, project.id, "superseded")
    stored = await repo.get_novel_evidence(span.id, project.id)
    assert stored.validity_status == km.EvidenceValidityStatus.STALE
    assert stored.stale_reason == "superseded" and stored.invalidated_reason is None
    assert await repo.mark_evidence_stale(span.id, project.id, "ignored repeated reason")
    assert (await repo.get_novel_evidence(span.id, project.id)).stale_reason == "superseded"

    assert await repo.invalidate_evidence(span.id, project.id, "explicit", invalidated_by="user-1")
    stored = await repo.get_novel_evidence(span.id, project.id)
    assert stored.validity_status == km.EvidenceValidityStatus.INVALIDATED
    assert stored.invalidated_reason == "explicit" and stored.stale_reason is None
    assert stored.invalidated_by == "user-1"

    assert await repo.restore_evidence_validity(span.id, project.id)
    stored = await repo.get_novel_evidence(span.id, project.id)
    assert stored.validity_status == km.EvidenceValidityStatus.VALID
    assert stored.invalidated_reason is None and stored.stale_reason is None
    assert await repo.update_novel_evidence(document_quote.id, project.id, {"quote": "A quote"})
    assert await repo.soft_delete_novel_evidence(document_quote.id, project.id)
    assert await repo.get_novel_evidence(document_quote.id, project.id) is None


async def test_evidence_supports_entity_alias_and_relationship(repo):
    project = await _make_project(repo)
    entity = await _make_entity(repo, project.id)
    other = await _make_entity(repo, project.id, "Bob", "bob")
    alias = await repo.create_novel_entity_alias(
        km.NovelEntityAlias(
            project_id=project.id,
            entity_id=entity.id,
            alias_type=km.EntityAliasType.NICKNAME,
            alias_text="Al",
            normalized_alias="al",
        )
    )
    relationship = await repo.create_relationship_superseding_atomic(
        _make_relationship(repo, project.id, entity.id, other.id, "evidence-relation")
    )
    evidence = await _make_evidence(repo, project.id, quote_hash="shared-evidence")

    entity_link = await repo.create_link(
        km.NovelEntityEvidence(project_id=project.id, entity_id=entity.id, evidence_id=evidence.id)
    )
    alias_link = await repo.create_link(
        km.NovelEntityAliasEvidence(project_id=project.id, alias_id=alias.id, evidence_id=evidence.id)
    )
    relation_link = await repo.create_link(
        km.NovelRelationshipEvidence(project_id=project.id, relationship_id=relationship.id, evidence_id=evidence.id)
    )
    assert entity_link.id and alias_link.id and relation_link.id
    assert len(await repo.list_links_by_evidence(evidence.id, project.id)) == 3
    assert (await repo.list_links_by_target(entity.id, project.id))[0].id == entity_link.id
    assert (await repo.list_links_by_target(alias.id, project.id))[0].id == alias_link.id
    assert (await repo.list_links_by_target(relationship.id, project.id))[0].id == relation_link.id

    # Repeated association is idempotent, and unlinking never removes evidence.
    duplicate = await repo.create_link(
        km.NovelEntityEvidence(project_id=project.id, entity_id=entity.id, evidence_id=evidence.id)
    )
    assert duplicate.id == entity_link.id
    assert await repo.delete_link(entity_link.id, project.id)
    assert await repo.get_novel_evidence(evidence.id, project.id) is not None


async def test_link_rejects_cross_project_and_database_fk_is_enforced(repo, novel_session):
    first_project = await _make_project(repo, "First")
    second_project = await _make_project(repo, "Second")
    entity = await _make_entity(repo, second_project.id)
    evidence = await _make_evidence(repo, first_project.id, quote_hash="first-project-evidence")

    wrong_link = km.NovelEntityEvidence(
        project_id=first_project.id,
        entity_id=entity.id,
        evidence_id=evidence.id,
    )
    assert await repo.create_link(wrong_link) is None
    with pytest.raises(IntegrityError):
        async with novel_session.begin_nested():
            novel_session.add(wrong_link)
            await novel_session.flush()


async def test_link_rollback_does_not_leave_half_association(repo, novel_session):
    project = await _make_project(repo)
    entity = await _make_entity(repo, project.id)
    evidence = await _make_evidence(repo, project.id, quote_hash="rollback-evidence")
    with pytest.raises(RuntimeError, match="force outer rollback"):
        async with novel_session.begin_nested():
            await repo.create_link(
                km.NovelEntityEvidence(project_id=project.id, entity_id=entity.id, evidence_id=evidence.id)
            )
            raise RuntimeError("force outer rollback")

    assert await repo.list_links_by_evidence(evidence.id, project.id) == []
    assert await repo.get_novel_evidence(evidence.id, project.id) is not None


async def test_merge_log_persists_snapshots_and_history(repo):
    project = await _make_project(repo)
    source = await _make_entity(repo, project.id, "Source", "source")
    target = await _make_entity(repo, project.id, "Target", "target")
    entry = await repo.create_novel_entity_merge_log(
        km.NovelEntityMergeLog(
            project_id=project.id,
            source_entity_id=source.id,
            target_entity_id=target.id,
            merge_type=km.MergeOperationType.MANUAL_MERGE,
            source_snapshot={"name": "Source", "review_status": "CANDIDATE"},
            target_snapshot={"name": "Target", "review_status": "CONFIRMED"},
        )
    )
    fetched = await repo.get_novel_entity_merge_log(entry.id, project.id)
    assert fetched.source_snapshot["name"] == "Source"
    assert fetched.target_snapshot["name"] == "Target"
    assert [item.id for item in await repo.list_merge_logs_by_project(project.id)] == [entry.id]
    assert [item.id for item in await repo.list_merge_logs_by_source(project.id, source.id)] == [entry.id]
    assert [item.id for item in await repo.list_merge_logs_by_target(project.id, target.id)] == [entry.id]
    assert not hasattr(repo, "delete_novel_entity_merge_log")


async def test_enqueue_is_idempotent_and_joins_external_transaction(repo, novel_session):
    project = await _make_project(repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    first = await repo.enqueue_invalidation_job_atomic(project.id, chapter.id, revision.id, None)
    second = await repo.enqueue_invalidation_job_atomic(project.id, chapter.id, revision.id, None)
    assert first.id == second.id
    assert len(await repo.list_pending_invalidation_jobs()) == 1

    second_revision = await _make_revision(repo, chapter.id, 2, base_revision_id=revision.id)
    with pytest.raises(RuntimeError, match="force enqueue rollback"):
        async with novel_session.begin_nested():
            await repo.enqueue_invalidation_job_atomic(project.id, chapter.id, second_revision.id, revision.id)
            raise RuntimeError("force enqueue rollback")
    assert [job.target_revision_id for job in await repo.list_pending_invalidation_jobs()] == [revision.id]


async def test_claim_complete_and_old_lease_fencing(repo):
    project = await _make_project(repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    job = await repo.create_invalidation_job(
        km.NovelKnowledgeInvalidationJob(project_id=project.id, chapter_id=chapter.id, target_revision_id=revision.id)
    )
    claimed = await repo.claim_invalidation_job(job.id, lease_seconds=60)
    assert claimed.status == km.InvalidationJobStatus.RUNNING
    assert claimed.attempt_count == 1 and claimed.lease_token and claimed.started_at
    assert claimed.lease_expires_at > claimed.started_at
    assert await repo.claim_invalidation_job(job.id, lease_seconds=60) is None
    assert await repo.complete_invalidation_job(job.id, "old-token") is False
    assert await repo.complete_invalidation_job(job.id, claimed.lease_token) is True
    stored = await repo.get_invalidation_job(job.id)
    assert stored.status == km.InvalidationJobStatus.DONE
    assert stored.lease_token is None and stored.lease_expires_at is None
    assert stored.finished_at is not None


async def test_fail_is_fenced_and_retryable_job_can_be_claimed(repo):
    project = await _make_project(repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    job = await repo.create_invalidation_job(
        km.NovelKnowledgeInvalidationJob(
            project_id=project.id,
            chapter_id=chapter.id,
            target_revision_id=revision.id,
            max_attempts=3,
        )
    )
    claim = await repo.claim_invalidation_job(job.id)
    assert await repo.fail_invalidation_job(job.id, "stale-token", "ignored") is False
    retry_at = utc_now() - timedelta(seconds=1)
    assert await repo.fail_invalidation_job(job.id, claim.lease_token, "temporary", next_retry_at=retry_at)
    stored = await repo.get_invalidation_job(job.id)
    assert stored.status == km.InvalidationJobStatus.PENDING
    assert stored.last_error == "temporary" and stored.lease_token is None
    assert [row.id for row in await repo.list_retryable_invalidation_jobs()] == [job.id]
    retry_claim = await repo.claim_invalidation_job(job.id)
    assert retry_claim.attempt_count == 2


async def test_live_lease_is_not_reclaimed_but_expired_lease_is(repo):
    project = await _make_project(repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    job = await repo.create_invalidation_job(
        km.NovelKnowledgeInvalidationJob(
            project_id=project.id,
            chapter_id=chapter.id,
            target_revision_id=revision.id,
            max_attempts=3,
        )
    )
    start = utc_now()
    claimed = await repo.claim_invalidation_job(job.id, lease_seconds=60, now=start)
    assert await repo.list_expired_running_invalidation_jobs(now=start + timedelta(seconds=30)) == []
    assert await repo.reclaim_expired_invalidation_jobs(now=start + timedelta(seconds=30)) == []

    reclaimed = await repo.reclaim_expired_invalidation_jobs(now=start + timedelta(seconds=61))
    assert [row.id for row in reclaimed] == [job.id]
    stored = await repo.get_invalidation_job(job.id)
    assert stored.status == km.InvalidationJobStatus.PENDING
    assert stored.lease_token is None and stored.lease_expires_at is None
    assert await repo.complete_invalidation_job(job.id, claimed.lease_token) is False


async def test_reclaim_exhausted_job_marks_failed(repo):
    project = await _make_project(repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    job = await repo.create_invalidation_job(
        km.NovelKnowledgeInvalidationJob(
            project_id=project.id,
            chapter_id=chapter.id,
            target_revision_id=revision.id,
            max_attempts=1,
        )
    )
    start = utc_now()
    await repo.claim_invalidation_job(job.id, lease_seconds=1, now=start)
    reclaimed = await repo.reclaim_expired_invalidation_jobs(now=start + timedelta(seconds=2))
    assert reclaimed[0].status == km.InvalidationJobStatus.FAILED
    assert reclaimed[0].finished_at is not None


async def test_superseded_revision_lookup_uses_revision_number(repo):
    project = await _make_project(repo)
    chapter, first = await _make_chapter_and_revision(repo, project.id, revision_number=1)
    second = await _make_revision(repo, chapter.id, 2, base_revision_id=first.id)
    third = await _make_revision(repo, chapter.id, 3, base_revision_id=second.id)
    assert await repo.list_superseded_revision_ids(chapter.id, 3) == [first.id, second.id]
    assert third.id not in await repo.list_superseded_revision_ids(chapter.id, 3)


async def test_concurrent_claim_has_exactly_one_winner(tmp_path):
    """Use two independent SQLite connections to exercise the update CAS."""
    db_path = tmp_path / "claim-race.sqlite"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path.as_posix()}",
        connect_args={"timeout": 10},
    )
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
            project = NovelProject(user_id="race-user", title="Race")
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
            job = km.NovelKnowledgeInvalidationJob(
                project_id=project.id,
                chapter_id=chapter.id,
                target_revision_id=revision.id,
            )
            session.add(job)
            await session.commit()
            job_id = job.id

        barrier = asyncio.Barrier(2)

        async def _worker():
            async with AsyncSession(engine, expire_on_commit=False) as session:
                async with session.begin():
                    await barrier.wait()
                    claimed = await AsyncDatabaseOps(session).claim_invalidation_job(job_id)
                    return claimed

        results = await asyncio.gather(_worker(), _worker())
        assert sum(result is not None for result in results) == 1
        winner = next(result for result in results if result is not None)
        assert winner.status == km.InvalidationJobStatus.RUNNING
        assert winner.attempt_count == 1
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------- #
# Entity merge (M2.3.4)
# --------------------------------------------------------------------------- #


async def test_merge_entities_atomic_migrates_knowledge_and_appends_log(repo):
    project = await _make_project(repo)
    source = await _make_entity(
        repo,
        project.id,
        "Ailin",
        "ailin",
        description="The healer",
        attributes={"age": 30, "title": "healer"},
        has_current_evidence=True,
    )
    target = await _make_entity(
        repo, project.id, "Ailin Prime", "ailin prime", description=" ", attributes={"title": "leader"}
    )
    bob = await _make_entity(repo, project.id, "Bob", "bob")

    # Alias knowledge: one migrates, one collides with an existing target alias.
    target_alias = await _make_alias(repo, project.id, target.id, "Queen", "queen")
    colliding_alias = await _make_alias(repo, project.id, source.id, "Queen", "queen")
    migrated_alias = await _make_alias(repo, project.id, source.id, "Little Ailin", "little ailin")

    # Relationship knowledge: outgoing, incoming, self link and duplicate.
    outgoing = await repo.create_relationship_superseding_atomic(
        _make_relationship(
            repo,
            project.id,
            source.id,
            bob.id,
            _assertion_key(project.id, source.id, bob.id, story_time="Spring"),
            story_time_start="Spring",
        )
    )
    incoming = await repo.create_relationship_superseding_atomic(
        _make_relationship(repo, project.id, bob.id, source.id, _assertion_key(project.id, bob.id, source.id))
    )
    self_link = await repo.create_relationship_superseding_atomic(
        _make_relationship(repo, project.id, source.id, target.id, "pre-merge-source-target-key")
    )
    winner = await repo.create_relationship_superseding_atomic(
        _make_relationship(
            repo,
            project.id,
            target.id,
            bob.id,
            _assertion_key(project.id, target.id, bob.id, story_time="Winter"),
            story_time_start="Winter",
        )
    )
    duplicate = await repo.create_relationship_superseding_atomic(
        _make_relationship(
            repo,
            project.id,
            source.id,
            bob.id,
            _assertion_key(project.id, source.id, bob.id, story_time="Winter"),
            story_time_start="Winter",
        )
    )

    # Evidence knowledge: one link is already held by the target, one moves.
    shared_evidence = await _make_evidence(repo, project.id, quote_hash="shared-evidence")
    moved_evidence = await _make_evidence(repo, project.id, quote_hash="moved-evidence")
    await repo.create_link(
        km.NovelEntityEvidence(project_id=project.id, entity_id=source.id, evidence_id=shared_evidence.id)
    )
    moved_link = await repo.create_link(
        km.NovelEntityEvidence(project_id=project.id, entity_id=source.id, evidence_id=moved_evidence.id)
    )
    await repo.create_link(
        km.NovelEntityEvidence(project_id=project.id, entity_id=target.id, evidence_id=shared_evidence.id)
    )

    result = await repo.merge_novel_entities_atomic(
        project.id, source.id, target.id, reason="same person", operated_by="user-1"
    )

    assert result.status == ENTITY_MERGE_MERGED
    assert (result.aliases_migrated, result.aliases_superseded) == (1, 1)
    assert (result.relationships_migrated, result.relationships_superseded, result.relationships_retracted) == (2, 1, 1)
    assert (result.entity_evidence_migrated, result.entity_evidence_kept) == (1, 1)

    # Source stays, with identity untouched and history preserved.
    stored_source = await repo.get_novel_entity(source.id, project.id)
    assert stored_source.review_status == km.KnowledgeReviewStatus.MERGED
    assert stored_source.merged_into_entity_id == target.id
    assert stored_source.gmt_deleted is None
    assert stored_source.name == "Ailin" and stored_source.description == "The healer"
    assert stored_source.attributes == {"age": 30, "title": "healer"}
    assert stored_source.row_version == 2

    # Target keeps its identity fields and absorbs only what it was missing.
    stored_target = await repo.get_novel_entity(target.id, project.id)
    assert stored_target.name == "Ailin Prime" and stored_target.normalized_name == "ailin prime"
    assert stored_target.entity_type == km.NovelEntityType.CHARACTER
    assert stored_target.description == "The healer"
    assert stored_target.attributes == {"title": "leader", "age": 30}
    assert stored_target.has_current_evidence is True
    assert stored_target.merged_into_entity_id is None
    assert stored_target.row_version == 2

    # Aliases: ownership moves for the live one, the conflicting one is retired.
    stored_migrated_alias = await repo.get_novel_entity_alias(migrated_alias.id, project.id)
    assert stored_migrated_alias.entity_id == target.id
    assert stored_migrated_alias.state == km.AssertionState.ACTIVE
    stored_colliding_alias = await repo.get_novel_entity_alias(colliding_alias.id, project.id)
    assert stored_colliding_alias.entity_id == source.id
    assert stored_colliding_alias.state == km.AssertionState.SUPERSEDED
    assert stored_colliding_alias.superseded_by_alias_id == target_alias.id

    # Relationships: endpoints rewritten, fingerprint recomputed with the helper.
    stored_outgoing = await repo.get_novel_relationship(outgoing.id, project.id)
    assert (stored_outgoing.source_entity_id, stored_outgoing.target_entity_id) == (target.id, bob.id)
    assert stored_outgoing.assertion_key == _assertion_key(project.id, target.id, bob.id, story_time="Spring")
    assert stored_outgoing.story_time_key == "Spring" and stored_outgoing.narrative_from_key == ""
    assert stored_outgoing.state == km.AssertionState.ACTIVE
    stored_incoming = await repo.get_novel_relationship(incoming.id, project.id)
    assert (stored_incoming.source_entity_id, stored_incoming.target_entity_id) == (bob.id, target.id)
    assert stored_incoming.assertion_key == _assertion_key(project.id, bob.id, target.id)

    stored_self_link = await repo.get_novel_relationship(self_link.id, project.id)
    assert stored_self_link.state == km.AssertionState.RETRACTED
    assert (stored_self_link.source_entity_id, stored_self_link.target_entity_id) == (source.id, target.id)
    assert stored_self_link.assertion_key == "pre-merge-source-target-key"

    stored_duplicate = await repo.get_novel_relationship(duplicate.id, project.id)
    assert stored_duplicate.state == km.AssertionState.SUPERSEDED
    assert stored_duplicate.superseded_by_relationship_id == winner.id
    assert (stored_duplicate.source_entity_id, stored_duplicate.target_entity_id) == (source.id, bob.id)

    # Evidence links: the duplicate stays on the source, the other one moves.
    source_links = await repo.list_links_by_target(source.id, project.id)
    assert [link.evidence_id for link in source_links] == [shared_evidence.id]
    target_links = await repo.list_links_by_target(target.id, project.id)
    assert {link.evidence_id for link in target_links} == {shared_evidence.id, moved_evidence.id}
    assert (await repo.get_link(moved_link.id, project.id)).entity_id == target.id

    # The audit row is append-only, snapshots are JSON-safe (enums as values).
    logs = await repo.list_merge_logs_by_project(project.id)
    assert len(logs) == 1
    merge_log = logs[0]
    assert (merge_log.source_entity_id, merge_log.target_entity_id) == (source.id, target.id)
    assert merge_log.merge_type == km.MergeOperationType.MANUAL_MERGE
    assert merge_log.reason == "same person" and merge_log.operated_by == "user-1"
    assert merge_log.source_snapshot["review_status"] == "CANDIDATE"
    assert merge_log.source_snapshot["row_version"] == 1
    assert merge_log.source_snapshot["attributes"] == {"age": 30, "title": "healer"}
    assert isinstance(merge_log.source_snapshot["gmt_created"], str)
    assert merge_log.source_snapshot["merged_into_entity_id"] is None
    assert len(merge_log.source_snapshot["aliases"]) == 2
    assert len(merge_log.source_snapshot["relationships"]) == 4
    assert len(merge_log.source_snapshot["entity_evidence"]) == 2
    assert merge_log.target_snapshot["review_status"] == "CANDIDATE"
    assert merge_log.target_snapshot["row_version"] == 2
    assert merge_log.target_snapshot["attributes"] == {"title": "leader", "age": 30}


async def test_merge_entities_atomic_is_idempotent_and_rejects_invalid_states(repo):
    project = await _make_project(repo)
    source = await _make_entity(repo, project.id, "Source", "source")
    target = await _make_entity(repo, project.id, "Target", "target")
    third = await _make_entity(repo, project.id, "Third", "third")

    first = await repo.merge_novel_entities_atomic(project.id, source.id, target.id)
    assert first.status == ENTITY_MERGE_MERGED

    replay = await repo.merge_novel_entities_atomic(project.id, source.id, target.id)
    assert replay.status == ENTITY_MERGE_ALREADY_MERGED
    assert replay.merge_log.id == first.merge_log.id
    assert len(await repo.list_merge_logs_by_project(project.id)) == 1
    # The replay must not bump versions a second time.
    assert (await repo.get_novel_entity(source.id, project.id)).row_version == 2
    assert (await repo.get_novel_entity(target.id, project.id)).row_version == 2

    assert (await repo.merge_novel_entities_atomic(project.id, source.id, source.id)).status == ENTITY_MERGE_SELF_MERGE
    assert (
        await repo.merge_novel_entities_atomic(project.id, source.id, third.id)
    ).status == ENTITY_MERGE_INVALID_STATE
    assert (
        await repo.merge_novel_entities_atomic(project.id, third.id, source.id)
    ).status == ENTITY_MERGE_INVALID_STATE

    other_project = await _make_project(repo, "Other")
    foreign = await _make_entity(repo, other_project.id, "Foreign", "foreign")
    assert (await repo.merge_novel_entities_atomic(project.id, foreign.id, target.id)).status == ENTITY_MERGE_NOT_FOUND
    assert (
        await repo.merge_novel_entities_atomic(project.id, "ne-missing", target.id)
    ).status == ENTITY_MERGE_NOT_FOUND

    # Failed attempts leave exactly the one log row from the successful merge.
    assert len(await repo.list_merge_logs_by_project(project.id)) == 1


async def test_merge_entities_atomic_rolls_back_whole_transaction(repo, novel_session, monkeypatch):
    project = await _make_project(repo)
    source = await _make_entity(repo, project.id, "Source", "source")
    target = await _make_entity(repo, project.id, "Target", "target")
    bob = await _make_entity(repo, project.id, "Bob", "bob")
    alias = await _make_alias(repo, project.id, source.id, "S", "s")
    relationship = await repo.create_relationship_superseding_atomic(
        _make_relationship(repo, project.id, source.id, bob.id, _assertion_key(project.id, source.id, bob.id))
    )

    def _explode(*args, **kwargs):
        raise RuntimeError("assertion key failure")

    # Fail *after* the alias migration so the savepoint rollback is observable.
    monkeypatch.setattr("aperag.novel.repositories.build_relationship_assertion_key", _explode)
    with pytest.raises(RuntimeError, match="assertion key failure"):
        async with novel_session.begin_nested():
            await repo.merge_novel_entities_atomic(project.id, source.id, target.id)

    await novel_session.refresh(alias)
    assert alias.entity_id == source.id
    await novel_session.refresh(relationship)
    assert (relationship.source_entity_id, relationship.target_entity_id) == (source.id, bob.id)
    await novel_session.refresh(source)
    assert source.review_status == km.KnowledgeReviewStatus.CANDIDATE
    assert source.merged_into_entity_id is None and source.row_version == 1
    await novel_session.refresh(target)
    assert target.row_version == 1
    assert await repo.list_merge_logs_by_project(project.id) == []
