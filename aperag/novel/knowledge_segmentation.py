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

"""Long-chapter segmentation for novel knowledge extraction (M2.7.3).

Pure, side-effect free helpers: nothing here touches the database, the object
store or the LLM.

The single invariant that makes segmentation safe is the **offset contract**:

- every segment is a plain ``content[start_offset:end_offset]`` slice of the
  chapter body, so ``chapter_content[segment.start_offset:segment.end_offset]
  == segment.content`` always holds;
- a segment's ``content`` is what the model sees, and its evidence quotes are
  therefore substrings of that slice;
- :func:`merge_segment_plans` shifts every evidence span back into chapter
  coordinates, so the persisted ``novel_evidence.span_start..span_end`` always
  address the *original* chapter body.

Segments overlap by ``overlap_chars`` characters. The ``core`` of a segment
(``overlap_start..overlap_end``) is the part no neighbour duplicates; overlap
regions are deliberately re-extracted by both neighbours, and the evidence
natural key (revision + absolute span + quote hash) collapses the duplicates
when the merged plan is persisted. No model-supplied offset is ever trusted.

Splitting prefers paragraph breaks, then sentence terminators (including the
CJK ones), then whitespace, and only then a hard character cut. Slicing is done
on Python ``str`` indices (Unicode code points), so a Chinese character is
never split; a cut that would separate a combining mark or a ZWJ emoji sequence
is moved back by one code point.
"""

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from aperag.novel.knowledge_extraction import (
    MAX_ALIASES,
    MAX_ENTITIES,
    MAX_EVIDENCE,
    MAX_RELATIONSHIPS,
    ExtractionPlan,
    ExtractionValidationError,
    PlanAlias,
    PlanEntity,
    PlanEvidence,
    PlanRelationship,
)

#: A chapter longer than this enters segment mode. Short chapters keep the
#: original single-call whole-chapter behaviour.
DEFAULT_SEGMENT_THRESHOLD_CHARS = 12000

#: Maximum number of characters sent to the model per segment.
DEFAULT_SEGMENT_MAX_CHARS = 6000

#: Characters duplicated between two neighbouring segments.
DEFAULT_SEGMENT_OVERLAP_CHARS = 400

#: Defensive bound: a single chapter never turns into an unbounded fan-out.
MAX_SEGMENTS = 24

#: Project-setting keys (``NovelProject.settings``) that tune the thresholds.
SETTING_THRESHOLD_CHARS = "knowledge_segment_threshold_chars"
SETTING_MAX_CHARS = "knowledge_segment_max_chars"
SETTING_OVERLAP_CHARS = "knowledge_segment_overlap_chars"

MIN_SEGMENT_CHARS = 500
MIN_THRESHOLD_CHARS = 1000
MAX_THRESHOLD_CHARS = 400000

_SENTENCE_TERMINATORS = "。！？；!?;…"
_CLOSING_MARKS = "”’」』）)】》〉\"'"
_COMBINING_MARKS = ("\u0300", "\u036f")
_ZWJ = "\u200d"


def _read_int(settings: Optional[dict], key: str, default: int) -> int:
    if not isinstance(settings, dict):
        return default
    value = settings.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


@dataclass(frozen=True)
class SegmentationConfig:
    """Resolved segmentation thresholds (validated, never negative)."""

    threshold_chars: int = DEFAULT_SEGMENT_THRESHOLD_CHARS
    max_chars: int = DEFAULT_SEGMENT_MAX_CHARS
    overlap_chars: int = DEFAULT_SEGMENT_OVERLAP_CHARS

    @classmethod
    def from_settings(cls, settings: Optional[dict]) -> "SegmentationConfig":
        """Build a sane config from ``NovelProject.settings`` (never raises)."""
        threshold = _read_int(settings, SETTING_THRESHOLD_CHARS, DEFAULT_SEGMENT_THRESHOLD_CHARS)
        threshold = max(MIN_THRESHOLD_CHARS, min(MAX_THRESHOLD_CHARS, threshold))
        max_chars = _read_int(settings, SETTING_MAX_CHARS, DEFAULT_SEGMENT_MAX_CHARS)
        max_chars = max(MIN_SEGMENT_CHARS, min(threshold, max_chars))
        overlap = _read_int(settings, SETTING_OVERLAP_CHARS, DEFAULT_SEGMENT_OVERLAP_CHARS)
        overlap = max(0, min(max_chars // 2, overlap))
        return cls(threshold_chars=threshold, max_chars=max_chars, overlap_chars=overlap)

    def is_segmentable(self, content: str) -> bool:
        return len(content) > self.threshold_chars

    def fingerprint(self) -> str:
        """Stable part of the extraction idempotency key.

        Changing a threshold changes what is actually sent to the model, so it
        must change the configuration key instead of silently reusing a run.
        """
        return f"seg:t{self.threshold_chars}:m{self.max_chars}:o{self.overlap_chars}"


@dataclass(frozen=True)
class KnowledgeSegment:
    """One slice of a chapter body in chapter coordinates.

    ``overlap_start``/``overlap_end`` delimit the *core* of the segment: the
    range that no neighbouring segment duplicates. ``start_offset``/``end_offset``
    delimit the whole slice, including the overlapped prefix/suffix.
    """

    index: int
    start_offset: int
    end_offset: int
    content: str
    overlap_start: int
    overlap_end: int

    @property
    def length(self) -> int:
        return self.end_offset - self.start_offset

    def to_metadata(self) -> Dict[str, object]:
        return {
            "index": self.index,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "overlap_start": self.overlap_start,
            "overlap_end": self.overlap_end,
        }


def _safe_cut(content: str, index: int) -> int:
    """Move a cut index back so it never separates a grapheme-ish cluster."""
    while index > 0 and index < len(content):
        previous = content[index - 1]
        current = content[index]
        if previous == _ZWJ or _COMBINING_MARKS[0] <= current <= _COMBINING_MARKS[1]:
            index -= 1
            continue
        break
    return index


def _find_break(content: str, start: int, hard_end: int, min_end: int) -> int:
    """Find the best split point in ``[min_end, hard_end]`` (absolute index)."""
    window = content[start:hard_end]
    min_pos = max(0, min_end - start)

    # 1. Paragraph boundary (blank line first, then a single newline).
    for separator in ("\n\n", "\n"):
        position = window.rfind(separator)
        if position >= min_pos:
            return start + position + len(separator)

    # 2. Sentence terminator, keeping trailing closing quotes/brackets.
    for position in range(len(window) - 1, min_pos - 1, -1):
        if window[position] in _SENTENCE_TERMINATORS:
            end = start + position + 1
            while end < hard_end and content[end] in _CLOSING_MARKS:
                end += 1
            return end

    # 3. Whitespace boundary.
    position = window.rfind(" ")
    if position >= min_pos:
        return start + position + 1

    # 4. Hard cut on a code point boundary.
    return _safe_cut(content, hard_end)


def segment_content(content: str, config: SegmentationConfig) -> List[KnowledgeSegment]:
    """Split ``content`` into overlapping segments, or return ``[]``.

    An empty list means "short chapter": the caller keeps the single-call
    whole-chapter path. The function never drops or reorders a character: every
    core range is contiguous, the cores cover the whole body, and each segment
    is an exact slice.
    """
    if not config.is_segmentable(content):
        return []

    total = len(content)
    max_chars = max(1, config.max_chars)
    overlap = max(0, min(config.overlap_chars, max_chars // 2))
    # Keep at least 60% of the window before looking for a soft boundary.
    min_fill = max(1, int(max_chars * 0.6))

    raw: List[Tuple[int, int]] = []
    start = 0
    while start < total:
        hard_end = min(start + max_chars, total)
        if hard_end >= total:
            end = total
        else:
            end = _find_break(content, start, hard_end, start + min_fill)
        if end <= start:  # pragma: no cover - guarded by min_fill > 0
            end = min(start + 1, total)
        raw.append((start, end))
        if end >= total:
            break
        if len(raw) >= MAX_SEGMENTS:
            # Refuse to build an unbounded fan-out (or one oversized tail):
            # the run fails with a clear validation error instead.
            raise ExtractionValidationError(
                "chapter exceeds the maximum segmented extraction size",
                details={"max_segments": MAX_SEGMENTS, "max_chars": max_chars, "length": total},
            )
        start = max(end - overlap, start + 1)

    segments: List[KnowledgeSegment] = []
    for index, (start_offset, end_offset) in enumerate(raw):
        core_start = 0 if index == 0 else start_offset
        core_end = end_offset if index == len(raw) - 1 else raw[index + 1][0]
        segments.append(
            KnowledgeSegment(
                index=index,
                start_offset=start_offset,
                end_offset=end_offset,
                content=content[start_offset:end_offset],
                overlap_start=core_start,
                overlap_end=core_end,
            )
        )
    return segments


# --------------------------------------------------------------------------- #
# Plan merging (chapter coordinates)
# --------------------------------------------------------------------------- #
def _check_merged_limit(name: str, count: int, maximum: int) -> None:
    if count > maximum:
        raise ExtractionValidationError(
            f"segmented extraction produced too many {name} ({count} > {maximum})",
            details={"field": name, "count": count, "max": maximum},
        )


def merge_segment_plans(pairs: Sequence[Tuple[KnowledgeSegment, ExtractionPlan]]) -> ExtractionPlan:
    """Merge per-segment plans into one authoritative chapter plan.

    Local keys are namespaced per segment (``s<index>:<key>``) so identical
    keys from different segments cannot collide, and every evidence span is
    shifted by ``segment.start_offset`` into chapter coordinates. Duplicate
    evidence found in the overlap is *kept in the plan* (both quotes now point
    at the same absolute span) and collapses later through the evidence natural
    key, which is also how the counters report ``evidence_reused``.
    """
    evidence: List[PlanEvidence] = []
    entities: List[PlanEntity] = []
    aliases: List[PlanAlias] = []
    relationships: List[PlanRelationship] = []

    for segment, plan in pairs:
        prefix = f"s{segment.index}:"
        for item in plan.evidence:
            evidence.append(
                PlanEvidence(
                    key=prefix + item.key,
                    quote=item.quote,
                    span_start=segment.start_offset + item.span_start,
                    span_end=segment.start_offset + item.span_end,
                    evidence_type=item.evidence_type,
                )
            )
        for item in plan.entities:
            entities.append(
                PlanEntity(
                    key=prefix + item.key,
                    name=item.name,
                    entity_type=item.entity_type,
                    description=item.description,
                    confidence=item.confidence,
                    evidence_keys=[prefix + key for key in item.evidence_keys],
                    existing_entity_id=item.existing_entity_id,
                )
            )
        for item in plan.aliases:
            aliases.append(
                PlanAlias(
                    key=prefix + item.key,
                    entity_key=prefix + item.entity_key,
                    alias_text=item.alias_text,
                    alias_type=item.alias_type,
                    description=item.description,
                    evidence_keys=[prefix + key for key in item.evidence_keys],
                )
            )
        for item in plan.relationships:
            relationships.append(
                PlanRelationship(
                    key=prefix + item.key,
                    source_entity_key=prefix + item.source_entity_key,
                    target_entity_key=prefix + item.target_entity_key,
                    relationship_type=item.relationship_type,
                    description=item.description,
                    is_directed=item.is_directed,
                    confidence=item.confidence,
                    evidence_keys=[prefix + key for key in item.evidence_keys],
                )
            )

    _check_merged_limit("evidence", len(evidence), MAX_EVIDENCE)
    _check_merged_limit("entities", len(entities), MAX_ENTITIES)
    _check_merged_limit("aliases", len(aliases), MAX_ALIASES)
    _check_merged_limit("relationships", len(relationships), MAX_RELATIONSHIPS)

    return ExtractionPlan(
        evidence=evidence,
        entities=entities,
        aliases=aliases,
        relationships=relationships,
    )


def segment_metadata(segments: Iterable[KnowledgeSegment]) -> Dict[str, object]:
    """JSON-safe segment plan description for the run's ``result_counts``."""
    segments = list(segments)
    return {
        "mode": "segment" if segments else "chapter",
        "count": len(segments),
        "segments": [segment.to_metadata() for segment in segments],
    }
