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

"""Pure helpers for the novel knowledge domain (M2.3.2 / M2.3.5).

This module holds side-effect free functions shared by the knowledge services:

- :func:`normalize_name` -- the recall-only name normalisation of §6.1. It is
  **never** an identity decision: two entities/aliases sharing a
  ``normalized_name`` are only *candidates* (§6.5).
- :func:`normalize_story_time` -- the deterministic story-time normalisation used
  inside the relationship idempotency fingerprint (§3.4).
- :func:`build_relationship_assertion_key` -- the deterministic ``sha256``
  fingerprint that backs the DB-level relationship idempotency constraint (§3.3).
- :func:`resolve_superseded_revision_ids` -- the invalidation scope of a body
  revision, walked along the ``ChapterRevision.base_revision_id`` chain (§10.1).

The ``assertion_key`` fingerprint deliberately does **not** use naive
``"|".join(...)`` concatenation: a canonical JSON encoding removes field-boundary
ambiguity and lets ``None`` (JSON ``null``) and ``""`` (JSON ``""``) produce
different keys.
"""

import hashlib
import json
import unicodedata
from typing import Any, Iterable, List, Optional

# Paired quotation / bracket punctuation stripped by ``normalize_name`` (§6.1).
_PAIRED_PUNCTUATION = "《》「」『』“”‘’（）()【】"

#: ``normalize_name`` truncates to this many characters (matches the column width).
_NORMALIZED_NAME_MAX_LENGTH = 512

#: The exact fingerprint field set (§3.3). Adding/removing a field is a
#: data-compatibility change and must not be done silently.
ASSERTION_KEY_FIELDS = (
    "project_id",
    "source_entity_id",
    "target_entity_id",
    "relationship_type",
    "is_directed",
    "narrative_from_chapter_id",
    "story_time_start",
)


def normalize_name(value: str) -> str:
    """Normalise a name/alias for retrieval only (§6.1).

    Steps, in order: NFKC unicode normalisation, trim + collapse whitespace,
    strip paired quotation/bracket punctuation, latin ``casefold`` (CJK is left
    untouched) and truncate to 512 characters.

    The result is used to compute ``normalized_name`` / ``normalized_alias``; it
    must never overwrite the original ``name`` / ``alias_text`` column.
    """
    if value is None:
        raise ValueError("name must not be None")
    text = unicodedata.normalize("NFKC", value)
    text = " ".join(text.split())
    for char in _PAIRED_PUNCTUATION:
        text = text.replace(char, "")
    text = text.casefold()
    return text[:_NORMALIZED_NAME_MAX_LENGTH]


def normalize_story_time(value: Optional[str]) -> Optional[str]:
    """Normalise ``story_time_start`` for fingerprinting (§3.4).

    Applies NFC unicode normalisation and trims leading/trailing whitespace only.
    The value is **not** lower-cased, internal whitespace and punctuation are
    kept, and ``""`` is *not* collapsed into ``None`` (``None`` is returned
    unchanged so the fingerprint can tell ``null`` from ``""``).
    """
    if value is None:
        return None
    return unicodedata.normalize("NFC", value).strip()


def _require_non_empty_str(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def build_relationship_assertion_key(
    project_id: str,
    source_entity_id: str,
    target_entity_id: str,
    relationship_type: str,
    is_directed: bool,
    narrative_from_chapter_id: Optional[str] = None,
    story_time_start: Optional[str] = None,
) -> str:
    """Return the deterministic ``sha256`` idempotency fingerprint of a relationship.

    Fingerprint fields (exactly the seven of §3.3): ``project_id``,
    ``source_entity_id``, ``target_entity_id``, ``relationship_type``,
    ``is_directed``, ``narrative_from_chapter_id`` and ``story_time_start``.

    Rules:

    - directed relationships keep the caller's endpoint order; undirected ones
      sort the two endpoint ids so ``A-B`` and ``B-A`` share a key;
    - ids are used verbatim (no case folding, no semantic normalisation);
    - ``relationship_type`` is only trimmed;
    - ``story_time_start`` is NFC-normalised and trimmed;
    - ``None`` and ``""`` encode differently (``null`` vs ``""``) and therefore
      yield different keys.

    Raises ``ValueError`` for illegal input rather than returning a bogus key.
    """
    _require_non_empty_str(project_id, "project_id")
    _require_non_empty_str(source_entity_id, "source_entity_id")
    _require_non_empty_str(target_entity_id, "target_entity_id")
    _require_non_empty_str(relationship_type, "relationship_type")
    if not isinstance(is_directed, bool):
        raise ValueError("is_directed must be a boolean")

    if is_directed:
        source, target = source_entity_id, target_entity_id
    else:
        source, target = sorted((source_entity_id, target_entity_id))
    if source == target:
        raise ValueError("source_entity_id and target_entity_id must differ")

    payload = {
        "project_id": project_id,
        "source_entity_id": source,
        "target_entity_id": target,
        "relationship_type": relationship_type.strip(),
        "is_directed": is_directed,
        "narrative_from_chapter_id": narrative_from_chapter_id,
        "story_time_start": normalize_story_time(story_time_start),
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class RevisionChainError(ValueError):
    """The ``base_revision_id`` chain of a chapter cannot be walked to its root.

    Raised for a dangling, cross-chapter or cyclic ``base_revision_id`` link.
    Such a chain makes the invalidation scope undeterminable, so callers must
    abort instead of falling back to a guess (for instance comparing
    ``revision_number``).
    """


def resolve_superseded_revision_ids(
    revisions: Iterable[Any],
    base_revision_id: Optional[str],
    *,
    chapter_id: Optional[str] = None,
) -> List[str]:
    """Return the revisions replaced by a new body revision, closest ancestor first.

    The invalidation scope of one body change is ``{base_revision_id} ∪
    ancestors(base_revision_id)`` (§10.1), i.e. exactly the versions the new
    revision replaced. ``base_revision_id`` itself (``None`` on a chapter's first
    save) is *included*; the new revision and anything created after it are
    **never** included, so a delayed job cannot mark the current body's evidence
    stale.

    ``revisions`` must be every revision of the chapter (they are append-only, so
    the list is complete). ``revision_number`` is deliberately not consulted: a
    restore/rollback revision keeps its own number order and must not widen the
    scope.

    Raises :class:`RevisionChainError` when a link is dangling, points into
    another chapter, or forms a cycle.
    """
    if base_revision_id is None:
        return []

    by_id = {getattr(revision, "id"): revision for revision in revisions}
    superseded: List[str] = []
    seen = set()
    current_id: Optional[str] = base_revision_id
    while current_id is not None:
        if current_id in seen:
            raise RevisionChainError(f"cycle in base_revision_id chain at revision {current_id}")
        revision = by_id.get(current_id)
        if revision is None:
            raise RevisionChainError(f"revision {current_id} is not a revision of the chapter")
        revision_chapter_id = getattr(revision, "chapter_id", chapter_id)
        if chapter_id is not None and revision_chapter_id != chapter_id:
            raise RevisionChainError(
                f"revision {current_id} belongs to chapter {revision_chapter_id}, not {chapter_id}"
            )
        seen.add(current_id)
        superseded.append(revision.id)
        current_id = getattr(revision, "base_revision_id", None)
    return superseded
