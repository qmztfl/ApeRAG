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

"""Service-layer tests for novel evidence (M2.3.3).

Everything runs against real SQLAlchemy models and the M2.3.1 repositories on the
shared in-memory SQLite ``novel_session`` fixture: no database behaviour is
mocked. The service is injected with that session, so its ``AsyncDatabaseOps``
and the ``AsyncDatabaseOps`` used to seed rows share one session and one
transaction (savepoint isolation is therefore exercised exactly as in
production).
"""

import hashlib

import pytest

from aperag.db.models import Collection, CollectionStatus, CollectionType, Document, DocumentStatus
from aperag.db.ops import AsyncDatabaseOps
from aperag.exceptions import (
    NovelEntityAliasNotFoundException,
    NovelEntityNotFoundException,
    NovelEvidenceConflictException,
    NovelEvidenceLinkNotFoundException,
    NovelEvidenceNotFoundException,
    NovelProjectNotFoundException,
    NovelRelationshipNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    EntityAliasType,
    EvidenceLinkType,
    EvidenceType,
    EvidenceValidityStatus,
    NovelEntity,
    NovelEntityAlias,
    NovelEntityEvidence,
    NovelEntityType,
    NovelRelationship,
)
from aperag.novel.models import ChapterRevision, NovelChapter, RevisionSourceType
from aperag.service.novel_evidence_service import NovelEvidenceService, _quote_hash
from aperag.service.novel_project_service import NovelProjectService

# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def repo(novel_session):
    return AsyncDatabaseOps(novel_session)


@pytest.fixture
def project_service(novel_session):
    return NovelProjectService(session=novel_session)


@pytest.fixture
def evidence_service(novel_session):
    return NovelEvidenceService(session=novel_session)


async def _make_project(project_service, session, user_id="user1", with_collection=True):
    """Create a project (optionally linked to a document collection)."""
    collection = None
    if with_collection:
        collection = Collection(
            title="Novel Collection",
            user=user_id,
            status=CollectionStatus.ACTIVE,
            type=CollectionType.DOCUMENT,
            config="{}",
        )
        session.add(collection)
        await session.flush()
    project = await project_service.create_project(
        user_id=user_id,
        title="Novel",
        collection_id=collection.id if collection else None,
        # The service creates a dedicated collection by default; this fixture
        # needs an explicitly empty ``collection_id`` for the legacy cases.
        with_dedicated_collection=with_collection,
    )
    return project, collection


async def _make_chapter_and_revision(repo, project_id, number=1):
    chapter = await repo.create_novel_chapter(
        NovelChapter(project_id=project_id, chapter_number=number, title=f"Chapter {number}")
    )
    revision = await repo.create_chapter_revision(
        ChapterRevision(
            chapter_id=chapter.id,
            revision_number=number,
            content_hash=f"hash-{chapter.id}-{number}",
            content_path=f"novel/{chapter.id}/{number}.md",
            content_format="markdown",
            word_count=10,
            source_type=RevisionSourceType.MANUAL,
        )
    )
    return chapter, revision


async def _make_revision(repo, chapter_id, number):
    return await repo.create_chapter_revision(
        ChapterRevision(
            chapter_id=chapter_id,
            revision_number=number,
            content_hash=f"hash-{chapter_id}-{number}",
            content_path=f"novel/{chapter_id}/{number}.md",
            content_format="markdown",
            word_count=10,
            source_type=RevisionSourceType.MANUAL,
        )
    )


async def _make_document(session, collection_id, user_id="user1", name="draft.md"):
    document = Document(
        user=user_id,
        name=name,
        status=DocumentStatus.PENDING,
        size=1,
        collection_id=collection_id,
    )
    session.add(document)
    await session.flush()
    return document


async def _make_entity(repo, project_id, name="Alice", normalized_name="alice"):
    return await repo.create_novel_entity(
        NovelEntity(
            project_id=project_id,
            entity_type=NovelEntityType.CHARACTER,
            name=name,
            normalized_name=normalized_name,
        )
    )


async def _make_alias(repo, project_id, entity_id, alias_text="Al", normalized_alias="al"):
    return await repo.create_novel_entity_alias(
        NovelEntityAlias(
            project_id=project_id,
            entity_id=entity_id,
            alias_type=EntityAliasType.NICKNAME,
            alias_text=alias_text,
            normalized_alias=normalized_alias,
        )
    )


async def _make_relationship(repo, project_id, source_id, target_id, key="key-1"):
    return await repo.create_relationship_superseding_atomic(
        NovelRelationship(
            project_id=project_id,
            relationship_type="ALLY",
            source_entity_id=source_id,
            target_entity_id=target_id,
            assertion_key=key,
        )
    )


# --------------------------------------------------------------------------- #
# 8.1 Evidence creation
# --------------------------------------------------------------------------- #


async def test_create_revision_span_evidence(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    evidence = await evidence_service.create_evidence(
        project.id,
        "user1",
        evidence_type=EvidenceType.NARRATION,
        chapter_id=chapter.id,
        revision_id=revision.id,
        span_start=0,
        span_end=5,
    )

    assert evidence.id.startswith("nev")
    assert evidence.chapter_id == chapter.id
    assert evidence.revision_id == revision.id
    assert evidence.document_id is None
    assert (evidence.span_start, evidence.span_end) == (0, 5)
    assert evidence.span_unit == "char"
    assert evidence.validity_status == EvidenceValidityStatus.VALID


async def test_create_chapter_level_evidence_without_revision(evidence_service, project_service, repo, novel_session):
    """A chapter mirror Document's evidence carries chapter_id but no revision_id."""
    project, collection = await _make_project(project_service, novel_session)
    chapter, _revision = await _make_chapter_and_revision(repo, project.id)
    document = await _make_document(novel_session, collection.id)

    evidence = await evidence_service.create_evidence(
        project.id,
        "user1",
        chapter_id=chapter.id,
        document_id=document.id,
        quote="Carol entered the room.",
    )

    assert evidence.chapter_id == chapter.id
    assert evidence.revision_id is None
    assert evidence.document_id == document.id
    assert evidence.quote_hash == hashlib.sha256(b"Carol entered the room.").hexdigest()


async def test_create_document_only_evidence(evidence_service, project_service, novel_session):
    project, collection = await _make_project(project_service, novel_session)
    document = await _make_document(novel_session, collection.id)

    evidence = await evidence_service.create_evidence(
        project.id, "user1", document_id=document.id, quote="A standalone document quote."
    )

    assert evidence.chapter_id is None
    assert evidence.revision_id is None
    assert evidence.document_id == document.id


async def test_create_revision_quote_evidence_without_span(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote="Hello world"
    )

    assert evidence.span_start is None
    assert evidence.quote_hash == hashlib.sha256(b"Hello world").hexdigest()


async def test_create_rejects_missing_project(evidence_service):
    with pytest.raises(NovelProjectNotFoundException):
        await evidence_service.create_evidence("np-missing", "user1", document_id="doc", quote="x")


async def test_create_rejects_missing_chapter(evidence_service, project_service, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(project.id, "user1", chapter_id="nc-missing", quote="x")


async def test_create_rejects_revision_of_another_chapter(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    first_chapter, _first_revision = await _make_chapter_and_revision(repo, project.id, number=1)
    _second_chapter, second_revision = await _make_chapter_and_revision(repo, project.id, number=2)

    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id, "user1", chapter_id=first_chapter.id, revision_id=second_revision.id, quote="x"
        )


async def test_create_rejects_revision_of_another_project(evidence_service, project_service, repo, novel_session):
    project_a, _ = await _make_project(project_service, novel_session, user_id="user1")
    project_b, _ = await _make_project(project_service, novel_session, user_id="user1")
    foreign_chapter, foreign_revision = await _make_chapter_and_revision(repo, project_b.id)

    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project_a.id, "user1", chapter_id=foreign_chapter.id, revision_id=foreign_revision.id, quote="x"
        )


async def test_create_rejects_revision_without_chapter(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    _chapter, revision = await _make_chapter_and_revision(repo, project.id)
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(project.id, "user1", revision_id=revision.id, quote="x")


async def test_create_rejects_missing_or_cross_project_document(evidence_service, project_service, novel_session):
    project, _collection = await _make_project(project_service, novel_session)
    other_project, other_collection = await _make_project(project_service, novel_session)
    foreign_document = await _make_document(novel_session, other_collection.id)

    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(project.id, "user1", document_id="doc-missing", quote="x")
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(project.id, "user1", document_id=foreign_document.id, quote="x")


async def test_create_rejects_missing_source(evidence_service, project_service, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(project.id, "user1", quote="x")


async def test_create_rejects_missing_anchor(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(project.id, "user1", chapter_id=chapter.id, revision_id=revision.id)


async def test_create_rejects_empty_quote_without_anchor(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote=""
        )


async def test_create_rejects_partial_or_invalid_span(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0
        )
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=-1, span_end=5
        )
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=5, span_end=3
        )
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id,
            "user1",
            chapter_id=chapter.id,
            revision_id=revision.id,
            span_start=0,
            span_end=5,
            span_unit="byte",
        )


async def test_create_rejects_span_without_revision(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, _revision = await _make_chapter_and_revision(repo, project.id)
    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(project.id, "user1", chapter_id=chapter.id, span_start=0, span_end=5)


async def test_create_computes_and_checks_quote_hash(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    matching = await evidence_service.create_evidence(
        project.id,
        "user1",
        chapter_id=chapter.id,
        revision_id=revision.id,
        quote="A quote",
        quote_hash=_quote_hash("A quote"),
    )
    assert matching.quote_hash == _quote_hash("A quote")

    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id,
            "user1",
            chapter_id=chapter.id,
            revision_id=revision.id,
            quote="A quote",
            quote_hash=_quote_hash("another quote"),
        )


# --------------------------------------------------------------------------- #
# 8.1b quote_hash format validation (M2.3.3.1)
# --------------------------------------------------------------------------- #

_DIGEST = _quote_hash("A quote")


@pytest.mark.parametrize(
    "bad_hash",
    [
        pytest.param(_DIGEST[:-1], id="63-chars-too-short"),
        pytest.param(_DIGEST + "0", id="65-chars-too-long"),
        pytest.param("sha256:" + _DIGEST, id="algorithm-prefix"),
        pytest.param(_DIGEST[:63] + "g", id="non-hex-character"),
        pytest.param(" " + _DIGEST[1:], id="leading-whitespace"),
        pytest.param(_DIGEST[:32] + " " + _DIGEST[33:], id="inner-whitespace"),
        pytest.param(_DIGEST[:32] + "-" + _DIGEST[33:], id="separator"),
        pytest.param("", id="empty-string"),
    ],
)
async def test_create_rejects_malformed_quote_hash(evidence_service, project_service, repo, novel_session, bad_hash):
    """A supplied quote_hash must be exactly 64 hex characters, with no quote."""
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    with pytest.raises(ValidationException) as excinfo:
        await evidence_service.create_evidence(
            project.id,
            "user1",
            chapter_id=chapter.id,
            revision_id=revision.id,
            quote_hash=bad_hash,
        )
    assert "quote_hash" in str(excinfo.value)
    assert await evidence_service.list_evidence(project.id, "user1", include_deleted=True) == []


async def test_create_rejects_malformed_quote_hash_even_with_quote(
    evidence_service, project_service, repo, novel_session
):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id,
            "user1",
            chapter_id=chapter.id,
            revision_id=revision.id,
            quote="A quote",
            quote_hash="sha256:" + _DIGEST,
        )


async def test_create_accepts_lowercase_quote_hash_anchor_without_quote(
    evidence_service, project_service, repo, novel_session
):
    """A well-formed hash is a sufficient anchor on its own (§3.4)."""
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote_hash=_DIGEST
    )

    assert evidence.quote is None
    assert evidence.quote_hash == _DIGEST
    assert evidence.span_start is None


async def test_create_accepts_uppercase_quote_hash_anchor(evidence_service, project_service, repo, novel_session):
    """Hex digits are case-insensitive: an upper-case digest is a valid anchor.

    A hash-only anchor has no quote to re-derive the digest from, so the stored
    value keeps the caller's text (existing behaviour).
    """
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    upper = _DIGEST.upper()

    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote_hash=upper
    )

    assert evidence.quote is None
    assert evidence.quote_hash == upper


async def test_create_accepts_uppercase_quote_hash_with_matching_quote(
    evidence_service, project_service, repo, novel_session
):
    """A hex digest is case-insensitive: an upper-case digest matches the quote."""
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    evidence = await evidence_service.create_evidence(
        project.id,
        "user1",
        chapter_id=chapter.id,
        revision_id=revision.id,
        quote="A quote",
        quote_hash=_DIGEST.upper(),
    )

    assert evidence.quote == "A quote"
    assert evidence.quote_hash == _DIGEST


async def test_create_accepts_lowercase_quote_hash_with_matching_quote(
    evidence_service, project_service, repo, novel_session
):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    evidence = await evidence_service.create_evidence(
        project.id,
        "user1",
        chapter_id=chapter.id,
        revision_id=revision.id,
        quote="A quote",
        quote_hash=_DIGEST,
    )

    assert evidence.quote == "A quote"
    assert evidence.quote_hash == _DIGEST


async def test_create_accepts_mixed_case_quote_hash_with_matching_quote(
    evidence_service, project_service, repo, novel_session
):
    """Mixed-case digests hash-identify the same value and are stored canonically."""
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    mixed = _DIGEST[:32].upper() + _DIGEST[32:]
    assert mixed != _DIGEST and mixed != _DIGEST.upper()

    evidence = await evidence_service.create_evidence(
        project.id,
        "user1",
        chapter_id=chapter.id,
        revision_id=revision.id,
        quote="A quote",
        quote_hash=mixed,
    )

    assert evidence.quote == "A quote"
    assert evidence.quote_hash == _DIGEST


async def test_create_rejects_uppercase_quote_hash_for_a_different_quote(
    evidence_service, project_service, repo, novel_session
):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    wrong = _quote_hash("another quote").upper()

    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id,
            "user1",
            chapter_id=chapter.id,
            revision_id=revision.id,
            quote="A quote",
            quote_hash=wrong,
        )
    assert await evidence_service.list_evidence(project.id, "user1", include_deleted=True) == []


async def test_create_quote_hash_must_match_the_exact_quote_text(
    evidence_service, project_service, repo, novel_session
):
    """The digest is over the raw UTF-8 text: no stripping or normalisation."""
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    with pytest.raises(ValidationException):
        await evidence_service.create_evidence(
            project.id,
            "user1",
            chapter_id=chapter.id,
            revision_id=revision.id,
            quote=" A quote ",
            quote_hash=_quote_hash("A quote"),
        )

    evidence = await evidence_service.create_evidence(
        project.id,
        "user1",
        chapter_id=chapter.id,
        revision_id=revision.id,
        quote=" A quote ",
        quote_hash=_quote_hash(" A quote "),
    )
    assert evidence.quote == " A quote "
    assert evidence.quote_hash == _quote_hash(" A quote ")


async def test_create_reuses_existing_row_for_a_valid_hash_anchor(
    evidence_service, project_service, repo, novel_session
):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    first = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote_hash=_DIGEST
    )
    repeated = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote_hash=_DIGEST
    )
    assert repeated.id == first.id


async def test_create_reuses_same_natural_key(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)

    first = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )
    repeated = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    assert repeated.id == first.id
    rows = await evidence_service.list_evidence(project.id, "user1")
    assert [row.id for row in rows] == [first.id]


async def test_create_does_not_merge_across_revisions_documents_or_types(
    evidence_service, project_service, repo, novel_session
):
    project, collection = await _make_project(project_service, novel_session)
    chapter, first_revision = await _make_chapter_and_revision(repo, project.id, number=1)
    second_revision = await _make_revision(repo, chapter.id, 2)
    first_document = await _make_document(novel_session, collection.id, name="a.md")
    second_document = await _make_document(novel_session, collection.id, name="b.md")

    same_span_a = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=first_revision.id, span_start=0, span_end=5
    )
    same_span_b = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=second_revision.id, span_start=0, span_end=5
    )
    assert same_span_a.id != same_span_b.id

    different_type = await evidence_service.create_evidence(
        project.id,
        "user1",
        evidence_type=EvidenceType.DIALOGUE,
        chapter_id=chapter.id,
        revision_id=first_revision.id,
        span_start=0,
        span_end=5,
    )
    assert different_type.id not in {same_span_a.id, same_span_b.id}

    doc_quote_a = await evidence_service.create_evidence(
        project.id, "user1", document_id=first_document.id, quote="Shared quote"
    )
    doc_quote_b = await evidence_service.create_evidence(
        project.id, "user1", document_id=second_document.id, quote="Shared quote"
    )
    assert doc_quote_a.id != doc_quote_b.id


async def test_create_race_returns_winner_without_duplicate(evidence_service, project_service, repo, novel_session):
    """A racing insert that loses the unique index must reuse the winner."""
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    winner = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    # Simulate the window in which a racing writer has not observed the winner
    # yet: the natural-key pre-check misses, so the insert hits the DB unique
    # index. The repository must then return the existing row instead of
    # swallowing the IntegrityError.
    async def _miss(*_args, **_kwargs):
        return None

    evidence_service.db_ops.find_novel_evidence_by_natural_key = _miss

    reused = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )
    assert reused.id == winner.id
    rows = await evidence_service.list_evidence(project.id, "user1")
    assert [row.id for row in rows] == [winner.id]


# --------------------------------------------------------------------------- #
# 8.2 Evidence reads and updates
# --------------------------------------------------------------------------- #


async def test_get_evidence_scopes_by_project(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    assert (await evidence_service.get_evidence(evidence.id, "user1")).id == evidence.id
    with pytest.raises(NovelProjectNotFoundException):
        await evidence_service.get_evidence(evidence.id, "user2")
    with pytest.raises(NovelEvidenceNotFoundException):
        await evidence_service.get_evidence("nev-missing", "user1")


async def test_list_evidence_filters_and_pagination(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    first = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=1
    )
    second = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=2, span_end=3
    )
    third = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=4, span_end=5
    )

    page_one = await evidence_service.list_evidence(project.id, "user1", limit=2)
    page_two = await evidence_service.list_evidence(project.id, "user1", limit=2, offset=2)
    assert len(page_one) == 2 and len(page_two) == 1
    assert {row.id for row in page_one} | {row.id for row in page_two} == {first.id, second.id, third.id}

    await evidence_service.mark_stale(second.id, "user1", "body advanced")
    stale = await evidence_service.list_evidence(project.id, "user1", validity_status=EvidenceValidityStatus.STALE)
    assert [row.id for row in stale] == [second.id]


async def test_list_evidence_shortcuts(evidence_service, project_service, repo, novel_session):
    project, collection = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    document = await _make_document(novel_session, collection.id)

    span = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )
    doc_level = await evidence_service.create_evidence(project.id, "user1", document_id=document.id, quote="doc quote")

    assert [row.id for row in await evidence_service.list_evidence_by_revision(project.id, "user1", revision.id)] == [
        span.id
    ]
    assert {row.id for row in await evidence_service.list_evidence_by_chapter(project.id, "user1", chapter.id)} == {
        span.id
    }
    assert [row.id for row in await evidence_service.list_evidence_by_document(project.id, "user1", document.id)] == [
        doc_level.id
    ]


async def test_soft_deleted_evidence_is_hidden_from_default_reads(
    evidence_service, project_service, repo, novel_session
):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    await evidence_service.delete_evidence(evidence.id, "user1")
    with pytest.raises(NovelEvidenceNotFoundException):
        await evidence_service.get_evidence(evidence.id, "user1")
    assert await evidence_service.list_evidence(project.id, "user1") == []
    assert [row.id for row in await evidence_service.list_evidence(project.id, "user1", include_deleted=True)] == [
        evidence.id
    ]
    with pytest.raises(NovelEvidenceNotFoundException):
        await evidence_service.delete_evidence(evidence.id, "user1")


async def test_update_evidence_recomputes_quote_hash(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote="original"
    )

    updated = await evidence_service.update_evidence(evidence.id, "user1", quote="changed")
    assert updated.quote == "changed"
    assert updated.quote_hash == _quote_hash("changed")

    with pytest.raises(ValidationException):
        await evidence_service.update_evidence(evidence.id, "user1", quote="")


async def test_update_evidence_reports_natural_key_conflict(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote="taken"
    )
    other = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote="free"
    )

    with pytest.raises(NovelEvidenceConflictException):
        await evidence_service.update_evidence(other.id, "user1", quote="taken")


async def test_update_evidence_rejects_identity_fields_and_validity_status(
    evidence_service, project_service, repo, novel_session
):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    for field in ("project_id", "chapter_id", "revision_id", "document_id", "validity_status"):
        with pytest.raises(TypeError):
            await evidence_service.update_evidence(evidence.id, "user1", **{field: "x"})


async def test_update_evidence_rejects_unknown_or_cross_project(evidence_service, project_service, repo, novel_session):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, quote="q"
    )

    with pytest.raises(NovelEvidenceNotFoundException):
        await evidence_service.update_evidence("nev-missing", "user1", quote="q2")
    with pytest.raises(NovelProjectNotFoundException):
        await evidence_service.update_evidence(evidence.id, "user2", quote="q2")


# --------------------------------------------------------------------------- #
# 8.3 Evidence links
# --------------------------------------------------------------------------- #


async def _seed_link_targets(novel_session, project_service, repo, with_collection=False):
    project, collection = await _make_project(project_service, novel_session, with_collection=with_collection)
    source = await _make_entity(repo, project.id, "Alice", "alice")
    target = await _make_entity(repo, project.id, "Bob", "bob")
    alias = await _make_alias(repo, project.id, source.id)
    relationship = await _make_relationship(repo, project.id, source.id, target.id)
    return project, collection, source, alias, relationship


async def test_link_entity_evidence_is_idempotent(evidence_service, project_service, repo, novel_session):
    project, _collection, entity, _alias, _relationship = await _seed_link_targets(novel_session, project_service, repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    link = await evidence_service.link_entity_evidence(
        project.id, "user1", entity_id=entity.id, evidence_id=evidence.id
    )
    assert isinstance(link, NovelEntityEvidence)
    assert link.link_type == EvidenceLinkType.SUPPORTS

    duplicate = await evidence_service.link_entity_evidence(
        project.id, "user1", entity_id=entity.id, evidence_id=evidence.id
    )
    assert duplicate.id == link.id
    assert len(await evidence_service.list_links_by_evidence(project.id, "user1", evidence.id)) == 1


async def test_link_alias_and_relationship_evidence(evidence_service, project_service, repo, novel_session):
    project, _collection, _entity, alias, relationship = await _seed_link_targets(novel_session, project_service, repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    alias_link = await evidence_service.link_alias_evidence(
        project.id, "user1", alias_id=alias.id, evidence_id=evidence.id
    )
    relationship_link = await evidence_service.link_relationship_evidence(
        project.id, "user1", relationship_id=relationship.id, evidence_id=evidence.id
    )
    assert alias_link.alias_id == alias.id
    assert relationship_link.relationship_id == relationship.id

    duplicate = await evidence_service.link_alias_evidence(
        project.id, "user1", alias_id=alias.id, evidence_id=evidence.id
    )
    assert duplicate.id == alias_link.id

    assert (await evidence_service.list_links_by_target(project.id, "user1", alias.id))[0].id == alias_link.id
    assert (await evidence_service.list_links_by_target(project.id, "user1", relationship.id))[
        0
    ].id == relationship_link.id
    assert len(await evidence_service.list_links_by_evidence(project.id, "user1", evidence.id)) == 2


async def test_link_rejects_cross_project_and_missing_targets(evidence_service, project_service, repo, novel_session):
    project, _collection, _entity, _alias, _relationship = await _seed_link_targets(
        novel_session, project_service, repo
    )
    other_project, _ = await _make_project(project_service, novel_session)
    foreign_entity = await _make_entity(repo, other_project.id, "Foreign", "foreign")
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    with pytest.raises(NovelEntityNotFoundException):
        await evidence_service.link_entity_evidence(
            project.id, "user1", entity_id=foreign_entity.id, evidence_id=evidence.id
        )
    with pytest.raises(NovelEntityNotFoundException):
        await evidence_service.link_entity_evidence(
            project.id, "user1", entity_id="ne-missing", evidence_id=evidence.id
        )
    with pytest.raises(NovelEntityAliasNotFoundException):
        await evidence_service.link_alias_evidence(project.id, "user1", alias_id="nea-missing", evidence_id=evidence.id)
    with pytest.raises(NovelRelationshipNotFoundException):
        await evidence_service.link_relationship_evidence(
            project.id, "user1", relationship_id="nrl-missing", evidence_id=evidence.id
        )
    with pytest.raises(NovelEvidenceNotFoundException):
        await evidence_service.link_entity_evidence(
            project.id, "user1", entity_id=foreign_entity.id, evidence_id="nev-missing"
        )


async def test_link_rejects_soft_deleted_target_and_evidence(evidence_service, project_service, repo, novel_session):
    project, _collection, entity, _alias, _relationship = await _seed_link_targets(novel_session, project_service, repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    await repo.soft_delete_novel_entity(entity.id, project.id)
    with pytest.raises(NovelEntityNotFoundException):
        await evidence_service.link_entity_evidence(project.id, "user1", entity_id=entity.id, evidence_id=evidence.id)

    await evidence_service.delete_evidence(evidence.id, "user1")
    fresh_entity = await _make_entity(repo, project.id, "Carol", "carol")
    with pytest.raises(NovelEvidenceNotFoundException):
        await evidence_service.link_entity_evidence(
            project.id, "user1", entity_id=fresh_entity.id, evidence_id=evidence.id
        )


async def test_link_validates_link_type_and_weight(evidence_service, project_service, repo, novel_session):
    project, _collection, entity, _alias, _relationship = await _seed_link_targets(novel_session, project_service, repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )

    with pytest.raises(ValidationException):
        await evidence_service.link_entity_evidence(
            project.id, "user1", entity_id=entity.id, evidence_id=evidence.id, link_type="SUPPORTS"
        )
    with pytest.raises(ValidationException):
        await evidence_service.link_entity_evidence(
            project.id, "user1", entity_id=entity.id, evidence_id=evidence.id, weight=1.5
        )
    with pytest.raises(ValidationException):
        await evidence_service.link_entity_evidence(
            project.id, "user1", entity_id=entity.id, evidence_id=evidence.id, weight=-0.1
        )
    with pytest.raises(ValidationException):
        await evidence_service.link_entity_evidence(
            project.id, "user1", entity_id=entity.id, evidence_id=evidence.id, weight=True
        )

    valid = await evidence_service.link_entity_evidence(
        project.id,
        "user1",
        entity_id=entity.id,
        evidence_id=evidence.id,
        link_type=EvidenceLinkType.CONTRADICTS,
        weight=0.5,
    )
    assert valid.link_type == EvidenceLinkType.CONTRADICTS


async def test_list_links_scopes_by_project(evidence_service, project_service, repo, novel_session):
    project, _collection, entity, _alias, _relationship = await _seed_link_targets(novel_session, project_service, repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )
    await evidence_service.link_entity_evidence(project.id, "user1", entity_id=entity.id, evidence_id=evidence.id)

    with pytest.raises(NovelProjectNotFoundException):
        await evidence_service.list_links_by_evidence(project.id, "user2", evidence.id)
    with pytest.raises(NovelProjectNotFoundException):
        await evidence_service.list_links_by_target(project.id, "user2", entity.id)


async def test_unlink_removes_only_the_link(evidence_service, project_service, repo, novel_session):
    project, _collection, entity, _alias, _relationship = await _seed_link_targets(novel_session, project_service, repo)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=0, span_end=5
    )
    link = await evidence_service.link_entity_evidence(
        project.id, "user1", entity_id=entity.id, evidence_id=evidence.id
    )

    await evidence_service.unlink_evidence(project.id, "user1", link.id)
    assert await repo.get_link(link.id, project.id) is None
    assert (await evidence_service.get_evidence(evidence.id, "user1")).id == evidence.id
    assert (await repo.get_novel_entity(entity.id, project.id)).id == entity.id

    with pytest.raises(NovelEvidenceLinkNotFoundException):
        await evidence_service.unlink_evidence(project.id, "user1", link.id)


# --------------------------------------------------------------------------- #
# 8.4 Validity transitions
# --------------------------------------------------------------------------- #


async def _make_valid_evidence(evidence_service, project_service, repo, novel_session, span=(0, 5)):
    project, _ = await _make_project(project_service, novel_session)
    chapter, revision = await _make_chapter_and_revision(repo, project.id)
    evidence = await evidence_service.create_evidence(
        project.id, "user1", chapter_id=chapter.id, revision_id=revision.id, span_start=span[0], span_end=span[1]
    )
    return project, evidence


async def test_mark_stale_is_idempotent_and_keeps_first_reason(evidence_service, project_service, repo, novel_session):
    _project, evidence = await _make_valid_evidence(evidence_service, project_service, repo, novel_session)

    stale = await evidence_service.mark_stale(evidence.id, "user1", "body advanced")
    assert stale.validity_status == EvidenceValidityStatus.STALE
    assert stale.stale_reason == "body advanced"
    assert stale.stale_at is not None
    assert stale.invalidated_reason is None

    again = await evidence_service.mark_stale(evidence.id, "user1", "another reason")
    assert again.validity_status == EvidenceValidityStatus.STALE
    assert again.stale_reason == "body advanced"


async def test_invalidate_keeps_reason_time_and_operator(evidence_service, project_service, repo, novel_session):
    _project, evidence = await _make_valid_evidence(evidence_service, project_service, repo, novel_session)

    invalidated = await evidence_service.invalidate(evidence.id, "user1", "explicit", invalidated_by="ops-user")
    assert invalidated.validity_status == EvidenceValidityStatus.INVALIDATED
    assert invalidated.invalidated_reason == "explicit"
    assert invalidated.invalidated_by == "ops-user"
    assert invalidated.invalidated_at is not None
    assert invalidated.stale_reason is None

    again = await evidence_service.invalidate(evidence.id, "user1", "other reason")
    assert again.invalidated_reason == "explicit"


async def test_stale_can_be_invalidated_and_restored(evidence_service, project_service, repo, novel_session):
    _project, evidence = await _make_valid_evidence(evidence_service, project_service, repo, novel_session)

    await evidence_service.mark_stale(evidence.id, "user1", "body advanced")
    invalidated = await evidence_service.invalidate(evidence.id, "user1", "explicit")
    assert invalidated.validity_status == EvidenceValidityStatus.INVALIDATED
    assert invalidated.stale_reason is None and invalidated.stale_at is None

    restored = await evidence_service.restore_validity(evidence.id, "user1")
    assert restored.validity_status == EvidenceValidityStatus.VALID
    assert restored.stale_reason is None and restored.stale_at is None
    assert restored.invalidated_reason is None and restored.invalidated_at is None
    assert restored.invalidated_by is None

    again = await evidence_service.restore_validity(evidence.id, "user1")
    assert again.validity_status == EvidenceValidityStatus.VALID


async def test_validity_transitions_reject_bad_input_and_cross_project(
    evidence_service, project_service, repo, novel_session
):
    project, evidence = await _make_valid_evidence(evidence_service, project_service, repo, novel_session)

    with pytest.raises(ValidationException):
        await evidence_service.mark_stale(evidence.id, "user1", "  ")
    with pytest.raises(ValidationException):
        await evidence_service.invalidate(evidence.id, "user1", "")

    with pytest.raises(NovelProjectNotFoundException):
        await evidence_service.mark_stale(evidence.id, "user2", "x")
    with pytest.raises(NovelProjectNotFoundException):
        await evidence_service.invalidate(evidence.id, "user2", "x")
    with pytest.raises(NovelProjectNotFoundException):
        await evidence_service.restore_validity(evidence.id, "user2")

    # A soft-deleted evidence can no longer transition.
    await evidence_service.delete_evidence(evidence.id, "user1")
    with pytest.raises(NovelEvidenceNotFoundException):
        await evidence_service.mark_stale(evidence.id, "user1", "x")


async def test_validity_cannot_be_changed_through_update_evidence(
    evidence_service, project_service, repo, novel_session
):
    _project, evidence = await _make_valid_evidence(evidence_service, project_service, repo, novel_session)
    with pytest.raises(TypeError):
        await evidence_service.update_evidence(evidence.id, "user1", validity_status=EvidenceValidityStatus.STALE)
