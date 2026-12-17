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

"""Service-layer tests for the novel knowledge domain (M2.3.2).

Everything runs against real SQLAlchemy models and the M2.3.1 repositories on an
in-memory SQLite database (the shared ``novel_session`` fixture): no DB access is
mocked. The services are injected with that session so all their calls share one
transaction-capable session.
"""

import pytest
from sqlalchemy.exc import IntegrityError

from aperag.exceptions import (
    NovelEntityAliasConflictException,
    NovelEntityAliasNotFoundException,
    NovelEntityNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelRelationshipNotFoundException,
    ValidationException,
)
from aperag.novel.knowledge_models import (
    AssertionState,
    EntityAliasType,
    KnowledgeReviewStatus,
    NovelEntity,
    NovelEntityType,
)
from aperag.novel.knowledge_resolution import build_relationship_assertion_key, normalize_name
from aperag.service.novel_entity_alias_service import NovelEntityAliasService
from aperag.service.novel_entity_service import NovelEntityService
from aperag.service.novel_project_service import NovelProjectService
from aperag.service.novel_relationship_service import NovelRelationshipService

# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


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


async def _make_project(project_service, user_id="user1", title="Novel"):
    return await project_service.create_project(user_id=user_id, title=title)


async def _make_entity(
    entity_service, project_id, user_id="user1", name="Alice", entity_type=NovelEntityType.CHARACTER
):
    return await entity_service.create_entity(project_id, user_id, entity_type=entity_type, name=name)


# --------------------------------------------------------------------------- #
# normalize_name
# --------------------------------------------------------------------------- #


def test_normalize_name_variants():
    assert normalize_name("  《Alice》  ") == "alice"
    assert normalize_name("ALICE") == "alice"
    assert normalize_name("Ａｌｉｃｅ") == "alice"  # full-width -> NFKC -> latin casefold
    assert normalize_name("Alice   Smith") == "alice smith"


# --------------------------------------------------------------------------- #
# assertion_key (pure function)
# --------------------------------------------------------------------------- #


def _key(**overrides):
    params = dict(
        project_id="np-1",
        source_entity_id="ne-a",
        target_entity_id="ne-b",
        relationship_type="ALLY",
        is_directed=True,
        narrative_from_chapter_id=None,
        story_time_start=None,
    )
    params.update(overrides)
    return build_relationship_assertion_key(**params)


def test_assertion_key_is_deterministic_sha256():
    assert _key() == _key()
    assert len(_key()) == 64
    int(_key(), 16)  # valid hex


def test_assertion_key_has_no_field_boundary_ambiguity():
    # A naive "|".join() would make these two inputs collide.
    assert _key(source_entity_id="a", target_entity_id="b|c") != _key(source_entity_id="a|b", target_entity_id="c")


def test_assertion_key_nfc_equivalence():
    assert _key(story_time_start="\u00e9") == _key(story_time_start="e\u0301")  # é vs e + combining acute


def test_assertion_key_distinguishes_null_from_empty_string():
    assert _key(story_time_start=None) != _key(story_time_start="")
    assert _key(narrative_from_chapter_id=None) != _key(narrative_from_chapter_id="")


def test_assertion_key_varies_with_project_id():
    assert _key(project_id="np-1") != _key(project_id="np-2")


def test_assertion_key_varies_with_story_time():
    assert _key(story_time_start="Spring") != _key(story_time_start="Winter")


def test_assertion_key_varies_with_narrative_from_chapter():
    assert _key(narrative_from_chapter_id="nc-1") != _key(narrative_from_chapter_id="nc-2")


def test_assertion_key_directed_reverses_differ():
    assert _key(source_entity_id="a", target_entity_id="b", is_directed=True) != _key(
        source_entity_id="b", target_entity_id="a", is_directed=True
    )


def test_assertion_key_undirected_endpoints_are_order_insensitive():
    assert _key(source_entity_id="a", target_entity_id="b", is_directed=False) == _key(
        source_entity_id="b", target_entity_id="a", is_directed=False
    )


def test_assertion_key_varies_with_relationship_type():
    assert _key(relationship_type="ALLY") != _key(relationship_type="ENEMY")
    # Only surrounding whitespace is trimmed; case is preserved.
    assert _key(relationship_type=" ALLY ") == _key(relationship_type="ALLY")


def test_assertion_key_rejects_invalid_input():
    with pytest.raises(ValueError):
        _key(project_id="")
    with pytest.raises(ValueError):
        _key(project_id="   ")
    with pytest.raises(ValueError):
        _key(source_entity_id="")
    with pytest.raises(ValueError):
        _key(target_entity_id="")
    with pytest.raises(ValueError):
        _key(source_entity_id="same", target_entity_id="same")
    with pytest.raises(ValueError):
        _key(relationship_type="   ")
    with pytest.raises(ValueError):
        _key(is_directed="yes")


# --------------------------------------------------------------------------- #
# Entity service
# --------------------------------------------------------------------------- #


async def test_entity_create_and_get(project_service, entity_service):
    project = await _make_project(project_service)
    entity = await entity_service.create_entity(
        project.id,
        "user1",
        entity_type=NovelEntityType.CHARACTER,
        name="Alice",
        review_status=KnowledgeReviewStatus.CONFIRMED,
    )
    assert entity.id.startswith("ne")
    assert entity.name == "Alice"
    assert entity.normalized_name == "alice"
    assert entity.review_status == KnowledgeReviewStatus.CONFIRMED

    fetched = await entity_service.get_entity(entity.id, "user1")
    assert fetched.id == entity.id


async def test_entity_same_name_coexist_and_candidate_lookup(project_service, entity_service):
    project = await _make_project(project_service)
    a = await _make_entity(entity_service, project.id, name="Alice")
    b = await _make_entity(entity_service, project.id, name="Alice")
    assert a.id != b.id

    candidates = await entity_service.find_entity_candidates_by_name(project.id, "user1", "  《Alice》 ")
    assert {c.id for c in candidates} == {a.id, b.id}
    assert await entity_service.find_entity_candidates_by_name(project.id, "user1", "Bob") == []


async def test_entity_rejects_invalid_review_status(project_service, entity_service):
    project = await _make_project(project_service)
    with pytest.raises(ValidationException):
        await entity_service.create_entity(
            project.id, "user1", entity_type=NovelEntityType.CHARACTER, name="Alice", review_status="CONFIRMED"
        )


async def test_entity_cross_project_access_is_rejected(project_service, entity_service):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id)

    with pytest.raises(NovelProjectNotFoundException):
        await entity_service.get_entity(entity.id, "user2")
    with pytest.raises(NovelProjectNotFoundException):
        await entity_service.list_entities(project.id, "user2")
    with pytest.raises(NovelProjectNotFoundException):
        await entity_service.update_entity(entity.id, "user2", description="x")
    with pytest.raises(NovelEntityNotFoundException):
        await entity_service.get_entity("ne-missing", "user1")


async def test_entity_update_and_soft_delete_keeps_history(project_service, entity_service, novel_session):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id, name="Alice")

    updated = await entity_service.update_entity(
        entity.id, "user1", name="Alice Smith", review_status=KnowledgeReviewStatus.CONFIRMED
    )
    assert updated.name == "Alice Smith"
    assert updated.normalized_name == "alice smith"
    assert updated.review_status == KnowledgeReviewStatus.CONFIRMED

    await entity_service.delete_entity(entity.id, "user1")
    with pytest.raises(NovelEntityNotFoundException):
        await entity_service.get_entity(entity.id, "user1")
    with pytest.raises(NovelEntityNotFoundException):
        await entity_service.delete_entity(entity.id, "user1")

    # The row is soft-deleted, never physically removed.
    stored = await novel_session.get(NovelEntity, entity.id)
    await novel_session.refresh(stored)
    assert stored is not None and stored.gmt_deleted is not None


async def test_entity_list_filters_by_type_and_review_status(project_service, entity_service):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob", entity_type=NovelEntityType.LOCATION)
    await entity_service.update_entity(bob.id, "user1", review_status=KnowledgeReviewStatus.CONFIRMED)

    characters = await entity_service.list_entities_by_type(project.id, "user1", NovelEntityType.CHARACTER)
    assert [row.id for row in characters] == [alice.id]
    confirmed = await entity_service.list_entities_by_review_status(
        project.id, "user1", KnowledgeReviewStatus.CONFIRMED
    )
    assert [row.id for row in confirmed] == [bob.id]

    with pytest.raises(ValidationException):
        await entity_service.list_entities_by_type(project.id, "user1", "CHARACTER")
    with pytest.raises(ValidationException):
        await entity_service.list_entities_by_review_status(project.id, "user1", "CONFIRMED")
    with pytest.raises(NovelProjectNotFoundException):
        await entity_service.list_entities_by_type(project.id, "user2", NovelEntityType.CHARACTER)


# --------------------------------------------------------------------------- #
# EntityAlias service
# --------------------------------------------------------------------------- #


async def test_alias_create_and_query(project_service, entity_service, alias_service):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id)

    alias = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.NICKNAME, alias_text="Al"
    )
    assert alias.normalized_alias == "al"
    assert alias.state == AssertionState.ACTIVE
    assert [a.id for a in await alias_service.list_aliases(project.id, "user1", entity_id=entity.id)] == [alias.id]
    assert [a.id for a in await alias_service.find_active_alias_candidates(project.id, "user1", "  Al ")] == [alias.id]


async def test_alias_requires_entity_in_same_project(project_service, entity_service, alias_service):
    project_a = await _make_project(project_service, title="A")
    project_b = await _make_project(project_service, title="B")
    foreign_entity = await _make_entity(entity_service, project_b.id, name="Bob")

    with pytest.raises(NovelEntityNotFoundException):
        await alias_service.create_alias(
            project_a.id,
            "user1",
            entity_id=foreign_entity.id,
            alias_type=EntityAliasType.ALIAS,
            alias_text="Bobby",
        )
    with pytest.raises(NovelEntityNotFoundException):
        await alias_service.create_alias(
            project_a.id, "user1", entity_id="ne-missing", alias_type=EntityAliasType.ALIAS, alias_text="Ghost"
        )


async def test_alias_active_uniqueness_conflict_is_reported(project_service, entity_service, alias_service):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id)
    original = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="The Fox"
    )

    # "THE FOX" normalises to the same "the fox" as "The Fox"; the DB partial
    # unique index fires and the service surfaces a business error.
    with pytest.raises(NovelEntityAliasConflictException):
        await alias_service.create_alias(
            project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="THE FOX"
        )

    # The rejected insert must not poison the shared session/transaction: the
    # caller can keep working and create a non-conflicting alias.
    retried = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="The Vixen"
    )
    assert {row.id for row in await alias_service.list_aliases(project.id, "user1")} == {original.id, retried.id}


async def test_alias_supersede_is_idempotent_and_keeps_history(project_service, entity_service, alias_service):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id)
    old = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="Old Name"
    )
    new = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="New Name"
    )

    superseded = await alias_service.supersede_alias(old.id, "user1", new.id)
    assert superseded.state == AssertionState.SUPERSEDED
    assert superseded.superseded_by_alias_id == new.id

    # Repeating the same request is idempotent.
    again = await alias_service.supersede_alias(old.id, "user1", new.id)
    assert again.state == AssertionState.SUPERSEDED

    history = await alias_service.list_aliases(project.id, "user1", state=AssertionState.SUPERSEDED)
    assert [a.id for a in history] == [old.id]
    assert [a.id for a in await alias_service.find_active_alias_candidates(project.id, "user1", "New Name")] == [new.id]

    with pytest.raises(NovelEntityAliasNotFoundException):
        await alias_service.supersede_alias(old.id, "user1", "nea-missing")


async def test_alias_supersede_requires_same_entity(project_service, entity_service, alias_service):
    """An alias may only be superseded by an alias of the very same entity."""
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")
    old = await alias_service.create_alias(
        project.id, "user1", entity_id=alice.id, alias_type=EntityAliasType.ALIAS, alias_text="Old Name"
    )
    foreign = await alias_service.create_alias(
        project.id, "user1", entity_id=bob.id, alias_type=EntityAliasType.ALIAS, alias_text="Bobby"
    )

    with pytest.raises(NovelInvalidOperationException) as excinfo:
        await alias_service.supersede_alias(old.id, "user1", foreign.id)
    assert "same entity" in str(excinfo.value)

    stored = await alias_service.get_alias(old.id, "user1")
    assert stored.state == AssertionState.ACTIVE
    assert stored.superseded_by_alias_id is None


async def test_alias_supersede_rejects_cross_project_replacement(project_service, entity_service, alias_service):
    project_a = await _make_project(project_service, title="A")
    project_b = await _make_project(project_service, title="B")
    entity_a = await _make_entity(entity_service, project_a.id, name="Alice")
    entity_b = await _make_entity(entity_service, project_b.id, name="Alice")
    old = await alias_service.create_alias(
        project_a.id, "user1", entity_id=entity_a.id, alias_type=EntityAliasType.ALIAS, alias_text="Old Name"
    )
    foreign = await alias_service.create_alias(
        project_b.id, "user1", entity_id=entity_b.id, alias_type=EntityAliasType.ALIAS, alias_text="New Name"
    )

    with pytest.raises(NovelEntityAliasNotFoundException):
        await alias_service.supersede_alias(old.id, "user1", foreign.id)
    assert (await alias_service.get_alias(old.id, "user1")).state == AssertionState.ACTIVE


async def test_alias_supersede_rejects_superseded_replacement(project_service, entity_service, alias_service):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id)

    async def _new_alias(text):
        return await alias_service.create_alias(
            project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text=text
        )

    source = await _new_alias("Source")
    middle = await _new_alias("Middle")
    newest = await _new_alias("Newest")

    await alias_service.supersede_alias(middle.id, "user1", newest.id)

    with pytest.raises(NovelInvalidOperationException) as excinfo:
        await alias_service.supersede_alias(source.id, "user1", middle.id)
    assert "replacement alias is not in an active state" in str(excinfo.value)
    assert (await alias_service.get_alias(source.id, "user1")).state == AssertionState.ACTIVE


async def test_alias_supersede_rejects_retracted_replacement(project_service, entity_service, alias_service):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id)
    source = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="Source"
    )
    retracted = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="Retracted"
    )
    await alias_service.db_ops.update_novel_entity_alias(retracted.id, project.id, {"state": AssertionState.RETRACTED})

    with pytest.raises(NovelInvalidOperationException) as excinfo:
        await alias_service.supersede_alias(source.id, "user1", retracted.id)
    assert "replacement alias is not in an active state" in str(excinfo.value)
    assert (await alias_service.get_alias(source.id, "user1")).state == AssertionState.ACTIVE


async def test_alias_supersede_still_rejects_non_supersedable_source(project_service, entity_service, alias_service):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id)
    source = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="Source"
    )
    first_replacement = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="First"
    )
    second_replacement = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="Second"
    )

    await alias_service.supersede_alias(source.id, "user1", first_replacement.id)

    with pytest.raises(NovelInvalidOperationException) as excinfo:
        await alias_service.supersede_alias(source.id, "user1", second_replacement.id)
    assert "not in a supersedable state" in str(excinfo.value)
    assert (await alias_service.get_alias(source.id, "user1")).superseded_by_alias_id == first_replacement.id


async def test_alias_soft_delete_and_cross_project_rejected(project_service, entity_service, alias_service):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id)
    alias = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="Al"
    )

    with pytest.raises(NovelProjectNotFoundException):
        await alias_service.get_alias(alias.id, "user2")

    await alias_service.delete_alias(alias.id, "user1")
    with pytest.raises(NovelEntityAliasNotFoundException):
        await alias_service.get_alias(alias.id, "user1")


async def test_alias_update_renormalizes_and_rejects_duplicates(project_service, entity_service, alias_service):
    project = await _make_project(project_service)
    entity = await _make_entity(entity_service, project.id)
    other_entity = await _make_entity(entity_service, project.id, name="Bob")

    alias = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="The Fox"
    )
    duplicate = await alias_service.create_alias(
        project.id, "user1", entity_id=entity.id, alias_type=EntityAliasType.ALIAS, alias_text="Vixen"
    )

    updated = await alias_service.update_alias(alias.id, "user1", alias_text="  《Little Fox》 ")
    assert updated.alias_text == "《Little Fox》"
    assert updated.normalized_alias == "little fox"
    assert updated.entity_id == entity.id  # the owning entity never changes

    # The ACTIVE uniqueness key is (entity_id, normalized_alias, alias_type): only
    # a rename inside the same entity *and* type collides.
    with pytest.raises(NovelEntityAliasConflictException):
        await alias_service.update_alias(duplicate.id, "user1", alias_text="Little Fox")

    # Changing the type is a plain update once the normalized text is unique.
    re_typed = await alias_service.update_alias(alias.id, "user1", alias_type=EntityAliasType.NICKNAME)
    assert re_typed.alias_type == EntityAliasType.NICKNAME

    # A different entity may hold the same alias text.
    foreign = await alias_service.create_alias(
        project.id, "user1", entity_id=other_entity.id, alias_type=EntityAliasType.ALIAS, alias_text="Vixen"
    )
    assert foreign.normalized_alias == "vixen"

    # No-op update returns the row untouched, and a foreign owner cannot update it.
    assert (await alias_service.update_alias(alias.id, "user1")).id == alias.id
    with pytest.raises(NovelProjectNotFoundException):
        await alias_service.update_alias(alias.id, "user2", description="nope")
    with pytest.raises(ValidationException):
        await alias_service.update_alias(alias.id, "user1", alias_text="   ")


# --------------------------------------------------------------------------- #
# Relationship service
# --------------------------------------------------------------------------- #


async def test_relationship_create_and_idempotency(project_service, entity_service, relationship_service):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")

    rel = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        story_time_start=" Spring ",
    )
    assert rel.id.startswith("nrl")
    assert rel.state == AssertionState.ACTIVE
    assert rel.story_time_key == "Spring"
    assert rel.narrative_from_key == ""
    assert len(rel.assertion_key) == 64

    repeated = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        story_time_start=" Spring ",
    )
    assert repeated.id == rel.id
    assert len(await relationship_service.list_relationships(project.id, "user1")) == 1
    assert (
        await relationship_service.get_active_relationship_by_assertion_key(project.id, "user1", rel.assertion_key)
    ).id == rel.id


async def test_relationship_undirected_endpoint_swap_is_idempotent(
    project_service, entity_service, relationship_service
):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")

    first = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="SIBLING",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        is_directed=False,
    )
    swapped = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="SIBLING",
        source_entity_id=bob.id,
        target_entity_id=alice.id,
        is_directed=False,
    )
    assert swapped.id == first.id
    assert len(await relationship_service.list_relationships(project.id, "user1")) == 1


async def test_relationship_rejects_cross_project_self_and_invalid(
    project_service, entity_service, relationship_service
):
    project_a = await _make_project(project_service, title="A")
    project_b = await _make_project(project_service, title="B")
    alice = await _make_entity(entity_service, project_a.id, name="Alice")
    foreign = await _make_entity(entity_service, project_b.id, name="Bob")

    with pytest.raises(NovelEntityNotFoundException):
        await relationship_service.create_relationship(
            project_a.id,
            "user1",
            relationship_type="ALLY",
            source_entity_id=alice.id,
            target_entity_id=foreign.id,
        )
    with pytest.raises(ValidationException):
        await relationship_service.create_relationship(
            project_a.id,
            "user1",
            relationship_type="ALLY",
            source_entity_id=alice.id,
            target_entity_id=alice.id,
        )
    with pytest.raises(ValidationException):
        await relationship_service.create_relationship(
            project_a.id,
            "user1",
            relationship_type="  ",
            source_entity_id=alice.id,
            target_entity_id=foreign.id,
        )


async def test_relationship_project_isolation(project_service, entity_service, relationship_service):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")
    rel = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
    )

    with pytest.raises(NovelProjectNotFoundException):
        await relationship_service.get_relationship(rel.id, "user2")
    with pytest.raises(NovelProjectNotFoundException):
        await relationship_service.list_relationships(project.id, "user2")


async def test_relationship_update_non_fingerprint_fields(project_service, entity_service, relationship_service):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")
    rel = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
    )

    updated = await relationship_service.update_relationship(
        rel.id, "user1", description="bond", story_time_end="Winter"
    )
    assert updated.description == "bond"
    assert updated.story_time_end == "Winter"
    assert updated.assertion_key == rel.assertion_key


async def test_relationship_supersede_is_atomic_and_keeps_history(
    project_service, entity_service, relationship_service
):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")

    old = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        story_time_start="Spring",
    )
    new = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        story_time_start="Winter",
        superseded_relationship_id=old.id,
    )
    assert new.id != old.id

    stored_old = await relationship_service.get_relationship(old.id, "user1")
    assert stored_old.state == AssertionState.SUPERSEDED
    assert stored_old.superseded_by_relationship_id == new.id
    assert stored_old.narrative_to_chapter_id == new.narrative_from_chapter_id

    history = await relationship_service.list_relationships(project.id, "user1", include_deleted=True)
    assert {r.id for r in history} == {old.id, new.id}
    active = await relationship_service.list_relationships_by_entity(project.id, "user1", alice.id, active_only=True)
    assert [r.id for r in active] == [new.id]

    with pytest.raises(NovelRelationshipNotFoundException):
        await relationship_service.create_relationship(
            project.id,
            "user1",
            relationship_type="ALLY",
            source_entity_id=alice.id,
            target_entity_id=bob.id,
            story_time_start="Summer",
            superseded_relationship_id="nrl-missing",
        )


async def test_relationship_explicit_supersede_is_idempotent(project_service, entity_service, relationship_service):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")

    old = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        story_time_start="Spring",
    )
    new = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        story_time_start="Winter",
    )

    superseded = await relationship_service.supersede_relationship(old.id, "user1", new.id)
    assert superseded.state == AssertionState.SUPERSEDED
    assert superseded.superseded_by_relationship_id == new.id

    again = await relationship_service.supersede_relationship(old.id, "user1", new.id)
    assert again.state == AssertionState.SUPERSEDED

    with pytest.raises(NovelRelationshipNotFoundException):
        await relationship_service.supersede_relationship(old.id, "user1", "nrl-missing")


async def test_relationship_supersede_rejects_cross_project_replacement(
    project_service, entity_service, relationship_service
):
    project_a = await _make_project(project_service, title="A")
    project_b = await _make_project(project_service, title="B")
    alice_a = await _make_entity(entity_service, project_a.id, name="Alice")
    bob_a = await _make_entity(entity_service, project_a.id, name="Bob")
    alice_b = await _make_entity(entity_service, project_b.id, name="Alice")
    bob_b = await _make_entity(entity_service, project_b.id, name="Bob")

    source = await relationship_service.create_relationship(
        project_a.id, "user1", relationship_type="ALLY", source_entity_id=alice_a.id, target_entity_id=bob_a.id
    )
    foreign = await relationship_service.create_relationship(
        project_b.id, "user1", relationship_type="ALLY", source_entity_id=alice_b.id, target_entity_id=bob_b.id
    )

    with pytest.raises(NovelRelationshipNotFoundException):
        await relationship_service.supersede_relationship(source.id, "user1", foreign.id)
    assert (await relationship_service.get_relationship(source.id, "user1")).state == AssertionState.ACTIVE


async def test_relationship_supersede_rejects_superseded_replacement(
    project_service, entity_service, relationship_service
):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")

    async def _new_relationship(story_time):
        return await relationship_service.create_relationship(
            project.id,
            "user1",
            relationship_type="ALLY",
            source_entity_id=alice.id,
            target_entity_id=bob.id,
            story_time_start=story_time,
        )

    source = await _new_relationship("Spring")
    middle = await _new_relationship("Winter")
    newest = await _new_relationship("Summer")

    await relationship_service.supersede_relationship(middle.id, "user1", newest.id)

    with pytest.raises(NovelInvalidOperationException) as excinfo:
        await relationship_service.supersede_relationship(source.id, "user1", middle.id)
    assert "replacement relationship is not in an active state" in str(excinfo.value)
    assert (await relationship_service.get_relationship(source.id, "user1")).state == AssertionState.ACTIVE


async def test_relationship_supersede_rejects_retracted_replacement(
    project_service, entity_service, relationship_service
):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")
    source = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        story_time_start="Spring",
    )
    retracted = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        story_time_start="Winter",
    )
    await relationship_service.db_ops.update_novel_relationship(
        retracted.id, project.id, {"state": AssertionState.RETRACTED}
    )

    with pytest.raises(NovelInvalidOperationException) as excinfo:
        await relationship_service.supersede_relationship(source.id, "user1", retracted.id)
    assert "replacement relationship is not in an active state" in str(excinfo.value)
    assert (await relationship_service.get_relationship(source.id, "user1")).state == AssertionState.ACTIVE


async def test_relationship_supersede_still_rejects_non_supersedable_source(
    project_service, entity_service, relationship_service
):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")

    async def _new_relationship(story_time):
        return await relationship_service.create_relationship(
            project.id,
            "user1",
            relationship_type="ALLY",
            source_entity_id=alice.id,
            target_entity_id=bob.id,
            story_time_start=story_time,
        )

    source = await _new_relationship("Spring")
    first_replacement = await _new_relationship("Winter")
    second_replacement = await _new_relationship("Summer")

    await relationship_service.supersede_relationship(source.id, "user1", first_replacement.id)

    with pytest.raises(NovelInvalidOperationException) as excinfo:
        await relationship_service.supersede_relationship(source.id, "user1", second_replacement.id)
    assert "not in a supersedable state" in str(excinfo.value)
    stored = await relationship_service.get_relationship(source.id, "user1")
    assert stored.superseded_by_relationship_id == first_replacement.id


async def test_relationship_failed_supersede_leaves_no_half_product(
    project_service, entity_service, relationship_service
):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")
    old = await relationship_service.create_relationship(
        project.id,
        "user1",
        relationship_type="ALLY",
        source_entity_id=alice.id,
        target_entity_id=bob.id,
        story_time_start="Spring",
    )

    # A non-existent narrative_from_chapter_id trips the composite FK inside the
    # atomic write; the savepoint rolls the whole replacement back.
    with pytest.raises(IntegrityError):
        await relationship_service.create_relationship(
            project.id,
            "user1",
            relationship_type="ALLY",
            source_entity_id=alice.id,
            target_entity_id=bob.id,
            story_time_start="Winter",
            narrative_from_chapter_id="nc-missing",
            superseded_relationship_id=old.id,
        )

    assert (await relationship_service.get_relationship(old.id, "user1")).state == AssertionState.ACTIVE
    active = await relationship_service.list_relationships_by_entity(project.id, "user1", alice.id, active_only=True)
    assert [r.id for r in active] == [old.id]


async def test_relationship_delete_is_scoped_and_idempotent(project_service, entity_service, relationship_service):
    project = await _make_project(project_service)
    alice = await _make_entity(entity_service, project.id, name="Alice")
    bob = await _make_entity(entity_service, project.id, name="Bob")
    relationship = await relationship_service.create_relationship(
        project.id, "user1", relationship_type="ALLY", source_entity_id=alice.id, target_entity_id=bob.id
    )

    with pytest.raises(NovelProjectNotFoundException):
        await relationship_service.delete_relationship(relationship.id, "user2")

    await relationship_service.delete_relationship(relationship.id, "user1")
    with pytest.raises(NovelRelationshipNotFoundException):
        await relationship_service.get_relationship(relationship.id, "user1")
    with pytest.raises(NovelRelationshipNotFoundException):
        await relationship_service.delete_relationship(relationship.id, "user1")

    # The assertion is only soft deleted: history stays readable when asked for.
    history = await relationship_service.list_relationships(project.id, "user1", include_deleted=True)
    assert [row.id for row in history] == [relationship.id]
    assert await relationship_service.list_relationships(project.id, "user1") == []
