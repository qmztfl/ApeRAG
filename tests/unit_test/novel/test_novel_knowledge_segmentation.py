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

"""Pure-function tests for M2.7.3 segmentation, prompt and context selection.

These tests never touch the database or the model: they pin the offset
contract, the prompt versions and the confirmed-context filtering rules that
the service layer relies on.
"""

import json

import pytest

from aperag.novel.knowledge_context import (
    ContextEntity,
    ContextRelationship,
    select_knowledge_context,
)
from aperag.novel.knowledge_extraction import (
    PROMPT_VERSION_CONTEXT,
    PROMPT_VERSION_LEGACY,
    ExtractionValidationError,
    build_context_prompt,
    build_extraction_plan,
    build_extraction_prompt,
    parse_extraction_response,
)
from aperag.novel.knowledge_segmentation import (
    SegmentationConfig,
    merge_segment_plans,
    segment_content,
    segment_metadata,
)


def _config(**overrides):
    values = dict(threshold_chars=200, max_chars=100, overlap_chars=20)
    values.update(overrides)
    return SegmentationConfig(**values)


def _long_chinese_text(paragraphs=12):
    return "\n\n".join(f"第{i}段：张三看着李四，沉声道：“从今日起，你便是我的徒弟。”" for i in range(paragraphs))


# --------------------------------------------------------------------------- #
# Segmentation and the offset contract
# --------------------------------------------------------------------------- #
def test_short_chapter_keeps_the_whole_chapter_path():
    config = _config()
    content = "很短的章节。" * 10
    assert len(content) <= config.threshold_chars
    assert segment_content(content, config) == []
    assert segment_metadata([]) == {"mode": "chapter", "count": 0, "segments": []}


def test_segments_are_exact_slices_and_cores_cover_the_chapter():
    config = _config()
    content = _long_chinese_text()
    segments = segment_content(content, config)

    assert len(segments) > 1
    for segment in segments:
        assert segment.content == content[segment.start_offset : segment.end_offset]
        assert 0 < segment.length <= config.max_chars
        assert segment.overlap_start <= segment.overlap_end

    # Cores are contiguous and together cover [0, len(content)).
    cores = [(segment.overlap_start, segment.overlap_end) for segment in segments]
    assert cores[0][0] == 0
    assert cores[-1][1] == len(content)
    for (_, previous_end), (current_start, _) in zip(cores, cores[1:]):
        assert previous_end == current_start
    for start, end in cores:
        assert end > start
    # Neighbouring segments really overlap.
    for previous, current in zip(segments, segments[1:]):
        assert current.start_offset < previous.end_offset
        assert previous.end_offset - current.start_offset <= config.overlap_chars


def test_boundaries_prefer_paragraph_and_sentence_breaks():
    config = _config(overlap_chars=0)
    content = "\n\n".join("甲乙丙丁戊己庚辛壬癸。" * 2 for _ in range(30))
    segments = segment_content(content, config)

    assert len(segments) > 2
    for segment in segments[:-1]:
        # A soft boundary leaves a newline or a sentence terminator at the end.
        assert segment.content[-1] in "。\n”，"


def test_offsets_survive_chinese_punctuation_newlines_and_emoji():
    chunk = "他说：“好。”\n\n她笑了😀，转身离开——没有回头。\n"
    content = chunk * 30
    config = _config(max_chars=80, overlap_chars=16)
    segments = segment_content(content, config)

    assert len(segments) > 1
    for segment in segments:
        assert content[segment.start_offset : segment.end_offset] == segment.content
        assert segment.content  # never an empty slice
    # No lone surrogate can appear: every slice round-trips through UTF-8.
    for segment in segments:
        assert segment.content.encode("utf-8").decode("utf-8") == segment.content


def test_oversized_chapter_is_refused_instead_of_overflowing():
    config = SegmentationConfig(threshold_chars=1000, max_chars=500, overlap_chars=0)
    with pytest.raises(ExtractionValidationError):
        segment_content("甲" * 20000, config)


def test_config_from_settings_is_validated_and_fingerprinted():
    config = SegmentationConfig.from_settings(
        {
            "knowledge_segment_threshold_chars": 10,
            "knowledge_segment_max_chars": 999999,
            "knowledge_segment_overlap_chars": 999999,
        }
    )
    assert config.threshold_chars >= 1000
    assert config.max_chars <= config.threshold_chars
    assert config.overlap_chars <= config.max_chars // 2

    default = SegmentationConfig.from_settings({})
    assert default == SegmentationConfig()
    assert default.fingerprint() == SegmentationConfig().fingerprint()
    assert default.fingerprint() != config.fingerprint()
    # Non-integer settings fall back to the defaults instead of raising.
    assert SegmentationConfig.from_settings({"knowledge_segment_max_chars": "big"}) == SegmentationConfig()


# --------------------------------------------------------------------------- #
# Plan merging
# --------------------------------------------------------------------------- #
def _payload(quote, *, existing_entity_id=None):
    entity = {
        "key": "e1",
        "name": "张三",
        "entity_type": "CHARACTER",
        "description": "师父",
        "confidence": 0.9,
        "evidence_keys": ["ev1"],
    }
    if existing_entity_id:
        entity["existing_entity_id"] = existing_entity_id
    return {
        "entities": [entity],
        "aliases": [],
        "relationships": [],
        "evidence": [{"key": "ev1", "quote": quote, "evidence_type": "NARRATION"}],
    }


def test_merge_shifts_every_span_into_chapter_coordinates():
    config = _config(overlap_chars=10)
    content = _long_chinese_text(6)
    segments = segment_content(content, config)
    pairs = []
    for segment in segments:
        quote = segment.content[:10]
        output = parse_extraction_response(json.dumps(_payload(quote), ensure_ascii=False))
        plan = build_extraction_plan(output, segment.content)
        pairs.append((segment, plan))

    merged = merge_segment_plans(pairs)

    assert len(merged.evidence) == len(segments)
    for item in merged.evidence:
        assert content[item.span_start : item.span_end] == item.quote
    assert all(item.key.startswith("s") for item in merged.evidence)
    assert len({item.key for item in merged.entities}) == len(segments)


# --------------------------------------------------------------------------- #
# Confirmed context selection
# --------------------------------------------------------------------------- #
def _entity(entity_id, name, *, aliases=(), description=None):
    return ContextEntity(
        id=entity_id,
        name=name,
        entity_type="CHARACTER",
        description=description,
        aliases=tuple(aliases),
    )


def test_context_selects_only_mentioned_entities_and_their_relationships():
    candidates = [
        _entity("ne_a", "张三", aliases=("三哥",), description="师父"),
        _entity("ne_b", "李四", aliases=("四儿",)),
        _entity("ne_c", "王五", description="未出场"),
    ]
    relationships = [
        ContextRelationship("ne_a", "ne_b", "师徒", "张三收李四为徒"),
        ContextRelationship("ne_a", "ne_c", "同乡"),
    ]

    context = select_knowledge_context(candidates, relationships, "张三对四儿说：跟我走。")

    assert [entity.id for entity in context.entities] == ["ne_a", "ne_b"]
    assert [(item.source_entity_id, item.target_entity_id) for item in context.relationships] == [("ne_a", "ne_b")]
    assert context.known_entity_ids() == frozenset({"ne_a", "ne_b"})
    block = context.to_prompt_block()
    assert "实体ID=ne_a" in block and "别名=三哥" in block
    assert "仅凭同名" in block and "ne_c" not in block


def test_context_never_includes_knowledge_not_in_the_chapter():
    context = select_knowledge_context([_entity("ne_a", "张三")], [], "完全无关的内容。")
    assert context.is_empty
    assert context.to_prompt_block() == ""


def test_context_budget_truncates_deterministically():
    candidates = [_entity(f"ne_{index}", f"人物{index}", description="描" * 50) for index in range(20)]
    content = "".join(f"人物{index}" for index in range(20))

    context = select_knowledge_context(candidates, [], content, max_entities=5, max_chars=120)

    assert context.truncated is True
    assert 0 < len(context.entities) <= 5
    assert [entity.name for entity in context.entities] == sorted(entity.name for entity in context.entities)


def test_context_handles_empty_input():
    empty = select_knowledge_context([], [], "任意正文")
    assert empty.is_empty and empty.entities == () and empty.relationships == ()


# --------------------------------------------------------------------------- #
# Prompt versions and identity references
# --------------------------------------------------------------------------- #
def test_context_prompt_marks_segments_and_keeps_versions_distinct():
    legacy = build_extraction_prompt("标题", "正文")
    whole = build_context_prompt("标题", "正文", context_block="实体ID=ne_a｜名称=张三")
    segmented = build_context_prompt(
        "标题", "正文", context_block="实体ID=ne_a｜名称=张三", segment_index=1, segment_total=3
    )

    assert "实体ID=ne_a" not in legacy
    assert "existing_entity_id" not in legacy
    assert "实体ID=ne_a" in whole and "existing_entity_id" in whole
    assert "第 2/3 段" in segmented
    assert "第 2/3 段" not in whole
    assert PROMPT_VERSION_LEGACY == "v1" and PROMPT_VERSION_CONTEXT == "v2"


def test_plan_accepts_known_and_rejects_unknown_entity_references():
    content = "张三看着李四，沉声道：“从今以后，你便是我的徒弟。”"
    known = frozenset({"ne_known"})

    accepted = build_extraction_plan(
        parse_extraction_response(json.dumps(_payload("张三看着李四", existing_entity_id="ne_known"))),
        content,
        known_entity_ids=known,
    )
    assert accepted.entities[0].existing_entity_id == "ne_known"

    with pytest.raises(ExtractionValidationError) as exc:
        build_extraction_plan(
            parse_extraction_response(json.dumps(_payload("张三看着李四", existing_entity_id="ne_ghost"))),
            content,
            known_entity_ids=known,
        )
    assert exc.value.details["existing_entity_id"] == "ne_ghost"

    # A reference without any context at all is rejected as well.
    with pytest.raises(ExtractionValidationError):
        build_extraction_plan(
            parse_extraction_response(json.dumps(_payload("张三看着李四", existing_entity_id="ne_ghost"))),
            content,
        )
