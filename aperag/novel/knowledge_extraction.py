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

"""Chapter knowledge extraction contract (M2.4.1).

This module is the pure, side-effect free half of the extraction pipeline:

- the structured output schema the LLM must return
  (:class:`NovelKnowledgeExtractionOutput`);
- the prompt builder (:func:`build_extraction_prompt`);
- parsing of the raw completion (:func:`parse_extraction_response`);
- validation and resolution into a write plan
  (:func:`build_extraction_plan`).

Nothing here touches the database, the object store or the LLM, so every rule
below can be tested in isolation. The service layer only persists a plan that
already passed all of these checks: **no unvalidated model output ever reaches
the knowledge tables**.

Evidence is the foundation of the plan. Every entity, alias and relationship
must reference at least one evidence item, and every evidence ``quote`` must be
an exact substring of the chapter revision body. Its ``[span_start, span_end)``
offsets are derived from the real text (never trusted from the model), which is
what keeps ``novel_evidence`` traceable to the revision it was extracted from.
"""

import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from aperag.novel.knowledge_models import EntityAliasType, EvidenceType, NovelEntityType
from aperag.utils import llm_response

# --------------------------------------------------------------------------- #
# Limits (defensive bounds on model output)
# --------------------------------------------------------------------------- #
MAX_ENTITIES = 200
MAX_ALIASES = 400
MAX_RELATIONSHIPS = 400
MAX_EVIDENCE = 400
MAX_NAME_LENGTH = 512  # novel_entity.name / novel_entity_alias.alias_text width
MAX_RELATIONSHIP_TYPE_LENGTH = 64  # novel_relationship.relationship_type width
MAX_DESCRIPTION_LENGTH = 4000
MAX_QUOTE_LENGTH = 2000

#: Prompt template versions. Each constant maps to a real, distinct template:
#: ``v1`` is the original whole-chapter prompt kept for compatibility, ``v2`` is
#: the context-aware prompt used for whole-chapter and segmented extraction
#: (the exact variant is recorded on the run as ``v2-chapter`` / ``v2-segment``).
PROMPT_VERSION_LEGACY = "v1"
PROMPT_VERSION_CONTEXT = "v2"
SUPPORTED_PROMPT_VERSIONS = frozenset({PROMPT_VERSION_LEGACY, PROMPT_VERSION_CONTEXT})


class ExtractionValidationError(ValueError):
    """The model output is not a valid, evidence-backed extraction result.

    The message is safe to store in an execution/task result; ``details`` may
    hold structured diagnostics.
    """

    def __init__(self, message: str, *, details: Optional[dict] = None):
        super().__init__(message)
        self.details = details or {}


# --------------------------------------------------------------------------- #
# Structured LLM output
# --------------------------------------------------------------------------- #
class ExtractedEvidence(BaseModel):
    """A verbatim quotation of the chapter body."""

    model_config = ConfigDict(extra="ignore")

    key: str = Field(..., description="Local reference used by other items")
    quote: str = Field(..., description="Verbatim substring of the chapter body")
    evidence_type: EvidenceType = EvidenceType.NARRATION


class ExtractedEntity(BaseModel):
    """A character (or other typed entity) mentioned in the chapter."""

    model_config = ConfigDict(extra="ignore")

    key: str
    name: str
    entity_type: NovelEntityType = NovelEntityType.CHARACTER
    description: Optional[str] = None
    confidence: Optional[float] = Field(None, ge=0, le=1)
    # Optional opt-in identity binding to an entity of the confirmed context.
    existing_entity_id: Optional[str] = None
    evidence_keys: List[str] = Field(..., min_length=1)


class ExtractedAlias(BaseModel):
    """An alias / title / nickname of an extracted entity."""

    model_config = ConfigDict(extra="ignore")

    key: str
    entity_key: str
    alias_text: str
    alias_type: EntityAliasType = EntityAliasType.ALIAS
    description: Optional[str] = None
    evidence_keys: List[str] = Field(..., min_length=1)


class ExtractedRelationship(BaseModel):
    """A relationship assertion between two extracted entities."""

    model_config = ConfigDict(extra="ignore")

    key: str
    source_entity_key: str
    target_entity_key: str
    relationship_type: str
    description: Optional[str] = None
    is_directed: bool = True
    confidence: Optional[float] = Field(None, ge=0, le=1)
    # A relationship without textual evidence must not be persisted.
    evidence_keys: List[str] = Field(..., min_length=1)


class NovelKnowledgeExtractionOutput(BaseModel):
    """The complete structured result of one chapter extraction."""

    model_config = ConfigDict(extra="ignore")

    entities: List[ExtractedEntity]
    aliases: List[ExtractedAlias]
    relationships: List[ExtractedRelationship]
    evidence: List[ExtractedEvidence]


# --------------------------------------------------------------------------- #
# Validated write plan
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class PlanEvidence:
    key: str
    quote: str
    span_start: int
    span_end: int
    evidence_type: EvidenceType


@dataclass(frozen=True)
class PlanEntity:
    key: str
    name: str
    entity_type: NovelEntityType
    description: Optional[str]
    confidence: Optional[float]
    evidence_keys: List[str]
    existing_entity_id: Optional[str] = None


@dataclass(frozen=True)
class PlanAlias:
    key: str
    entity_key: str
    alias_text: str
    alias_type: EntityAliasType
    description: Optional[str]
    evidence_keys: List[str]


@dataclass(frozen=True)
class PlanRelationship:
    key: str
    source_entity_key: str
    target_entity_key: str
    relationship_type: str
    description: Optional[str]
    is_directed: bool
    confidence: Optional[float]
    evidence_keys: List[str]


@dataclass(frozen=True)
class ExtractionPlan:
    evidence: List[PlanEvidence] = field(default_factory=list)
    entities: List[PlanEntity] = field(default_factory=list)
    aliases: List[PlanAlias] = field(default_factory=list)
    relationships: List[PlanRelationship] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Prompt
# --------------------------------------------------------------------------- #
_OUTPUT_RULES = """【输出要求】
1. 只输出一个 JSON 对象，不要输出任何解释文字或 Markdown 代码块。
2. JSON 必须包含四个数组字段：entities、aliases、relationships、evidence（没有内容时输出空数组 []）。
3. evidence 中的 quote 必须逐字复制自【章节正文】，不得改写、补字或拼接；每条 evidence 都要有唯一的 key。
4. 每个 entity / alias / relationship 必须通过 evidence_keys 引用至少一条 evidence，否则该条目无效。
5. relationship 的 source_entity_key 与 target_entity_key 必须引用 entities 中已存在的 key，且两者不能相同。
6. entity_type 取值：CHARACTER、ORGANIZATION、LOCATION、ITEM、CREATURE、CONCEPT；人物实体使用 CHARACTER。
7. alias_type 取值：ALIAS、TITLE、NICKNAME、PSEUDONYM、FORMER_NAME、MISNOMER。
8. confidence 为 0 到 1 之间的小数，无法判断时可省略。
9. 只抽取正文中有证据支持的事实，不要依据常识或推测补充内容。

【JSON 结构示例】
{
  "entities": [
    {"key": "e1", "name": "张三", "entity_type": "CHARACTER", "description": "主角", "confidence": 0.9, "evidence_keys": ["ev1"]}
  ],
  "aliases": [
    {"key": "a1", "entity_key": "e1", "alias_text": "三哥", "alias_type": "NICKNAME", "description": null, "evidence_keys": ["ev1"]}
  ],
  "relationships": [
    {"key": "r1", "source_entity_key": "e1", "target_entity_key": "e2", "relationship_type": "师徒", "description": "张三收李四为徒", "is_directed": true, "confidence": 0.8, "evidence_keys": ["ev2"]}
  ],
  "evidence": [
    {"key": "ev1", "quote": "原文中的逐字片段", "evidence_type": "NARRATION"},
    {"key": "ev2", "quote": "原文中的另一段逐字片段", "evidence_type": "DIALOGUE"}
  ]
}"""


def build_extraction_prompt(title: str, content: str) -> str:
    """Build the extraction prompt for one chapter body.

    The prompt is assembled by concatenation (not ``str.format``) so the JSON
    example's braces stay literal.
    """
    return (
        "你是一名小说知识抽取助手。请阅读下面的小说章节正文，抽取人物实体、人物别名、"
        "人物关系以及支持这些结论的原文证据。\n\n"
        "【章节标题】\n"
        f"{title or ''}\n\n"
        "【章节正文】\n"
        f"{content}\n\n"
        f"{_OUTPUT_RULES}"
    )


_CONTEXT_OUTPUT_RULES = """
【实体身份引用（可选）】
10. 如果【已确认知识】中已有同一个人物/组织，且当前正文明确指向它，可以在该 entity 中增加
    "existing_entity_id": "<已确认知识中的实体ID>"；仅凭同名不得认定同一人物，存在化名、
    转世、身份变化等歧义时不要填写，仍然抽取为新的候选实体。
11. existing_entity_id 只能取自【已确认知识】列出的实体 ID，不得编造；填写后该 entity 的名称
    仍需来自当前正文，并且仍然必须提供 evidence_keys。
12. 已确认知识只能帮助识别身份，不是当前章节的原文证据；所有 quote 必须逐字复制自本次提供的正文。"""


def build_context_prompt(
    title: str,
    content: str,
    *,
    context_block: str = "",
    segment_index: Optional[int] = None,
    segment_total: Optional[int] = None,
) -> str:
    """Build the context-aware (``v2``) extraction prompt.

    Used for whole short chapters and for every segment of a long chapter. When
    ``segment_index`` is set, the prompt states that the text is one part of the
    chapter so the model never assumes it sees the whole story, and that quotes
    must come from this part only.
    """
    parts = [
        "你是一名小说知识抽取助手。请阅读下面的小说章节正文，抽取人物实体、人物别名、"
        "人物关系以及支持这些结论的原文证据。\n\n",
    ]
    if segment_index is not None:
        total = segment_total or (segment_index + 1)
        parts.append(
            "【分段说明】\n"
            f"当前正文是整章的第 {segment_index + 1}/{total} 段，可能与前后的分段有少量重叠。"
            "只抽取本段正文中出现的明确事实；quote 必须逐字复制自本段正文，不要引用本段之外的文字。\n\n"
        )
    if context_block:
        parts.append(f"{context_block}\n\n")
    parts.append(f"【章节标题】\n{title or ''}\n\n")
    parts.append(f"【章节正文】\n{content}\n\n")
    parts.append(_OUTPUT_RULES)
    parts.append(_CONTEXT_OUTPUT_RULES)
    return "".join(parts)


# --------------------------------------------------------------------------- #
# Parsing & validation helpers
# --------------------------------------------------------------------------- #
def _require_text(value: Optional[str], field_name: str, *, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ExtractionValidationError(f"{field_name} must be a non-empty string")
    text = value.strip()
    if len(text) > max_length:
        raise ExtractionValidationError(
            f"{field_name} is too long ({len(text)} > {max_length})",
            details={"field": field_name, "length": len(text), "max_length": max_length},
        )
    return text


def _optional_text(value: Optional[str], field_name: str, *, max_length: int) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ExtractionValidationError(f"{field_name} must be a string or null")
    if len(value) > max_length:
        raise ExtractionValidationError(
            f"{field_name} is too long ({len(value)} > {max_length})",
            details={"field": field_name, "length": len(value), "max_length": max_length},
        )
    return value


def _collect_keys(items: List[object], field_name: str) -> set:
    """Collect local reference keys, rejecting blanks and duplicates."""
    seen = set()
    for item in items:
        key = getattr(item, "key", None)
        if not isinstance(key, str) or not key.strip():
            raise ExtractionValidationError(f"{field_name} contains an item without a key")
        normalized = key.strip()
        if normalized in seen:
            raise ExtractionValidationError(
                f"{field_name} contains a duplicate key: {normalized}", details={"key": normalized}
            )
        seen.add(normalized)
    return seen


def parse_extraction_response(raw: str) -> NovelKnowledgeExtractionOutput:
    """Parse the raw LLM completion into the structured schema.

    Raises :class:`ExtractionValidationError` for malformed JSON, a non-object
    payload, or any schema violation (missing fields, wrong types, unknown enum
    values, out-of-range confidence, empty evidence reference lists).
    """
    try:
        payload = llm_response.parse_json(raw or "")
    except (json.JSONDecodeError, TypeError) as exc:
        raise ExtractionValidationError(f"LLM output is not valid JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise ExtractionValidationError("LLM output must be a JSON object")

    try:
        return NovelKnowledgeExtractionOutput.model_validate(payload)
    except ValidationError as exc:
        raise ExtractionValidationError(
            "LLM output does not match the extraction schema",
            details={"errors": str(exc)[:2000]},
        ) from exc


def _resolve_evidence(output: NovelKnowledgeExtractionOutput, content: str) -> List[PlanEvidence]:
    if len(output.evidence) > MAX_EVIDENCE:
        raise ExtractionValidationError(
            f"too many evidence items ({len(output.evidence)} > {MAX_EVIDENCE})",
            details={"count": len(output.evidence), "max": MAX_EVIDENCE},
        )
    _collect_keys(output.evidence, "evidence")

    plan: List[PlanEvidence] = []
    for item in output.evidence:
        key = item.key.strip()
        if not isinstance(item.quote, str) or not item.quote.strip():
            raise ExtractionValidationError(f"evidence {key} has an empty quote", details={"evidence_key": key})
        if len(item.quote) > MAX_QUOTE_LENGTH:
            raise ExtractionValidationError(
                f"evidence {key} quote is too long ({len(item.quote)} > {MAX_QUOTE_LENGTH})",
                details={"evidence_key": key, "length": len(item.quote)},
            )
        # The span is derived from the real body; the model never supplies it.
        start = content.find(item.quote)
        if start < 0:
            raise ExtractionValidationError(
                f"evidence {key} quote does not occur in the chapter body",
                details={"evidence_key": key},
            )
        plan.append(
            PlanEvidence(
                key=key,
                quote=item.quote,
                span_start=start,
                span_end=start + len(item.quote),
                evidence_type=item.evidence_type,
            )
        )
    return plan


def _validate_evidence_refs(keys: List[str], evidence_keys: set, owner: str, owner_key: str) -> List[str]:
    """Validate an ``evidence_keys`` list: non-empty and every key resolvable."""
    if not keys:
        raise ExtractionValidationError(
            f"{owner} {owner_key} has no evidence", details={"owner": owner, "key": owner_key}
        )
    resolved: List[str] = []
    for raw_key in keys:
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ExtractionValidationError(
                f"{owner} {owner_key} references an empty evidence key",
                details={"owner": owner, "key": owner_key},
            )
        key = raw_key.strip()
        if key not in evidence_keys:
            raise ExtractionValidationError(
                f"{owner} {owner_key} references unknown evidence: {key}",
                details={"owner": owner, "key": owner_key, "evidence_key": key},
            )
        resolved.append(key)
    return resolved


def build_extraction_plan(
    output: NovelKnowledgeExtractionOutput,
    content: str,
    *,
    known_entity_ids: Optional[frozenset] = None,
) -> ExtractionPlan:
    """Validate the schema output against the body and resolve a write plan.

    Checks performed:

    - list size limits and unique local keys;
    - non-empty, bounded names / alias texts / relationship types;
    - each evidence quote is an exact substring of ``content``; its span is
      derived from the real text;
    - every entity / alias / relationship references at least one known
      evidence item;
    - alias ``entity_key`` and relationship endpoints resolve to known entities,
      and a relationship never connects an entity to itself;
    - an optional ``existing_entity_id`` must be one of ``known_entity_ids``
      (the confirmed context of this prompt). A hallucinated or foreign id is a
      validation error, never a silent identity binding.

    Raises :class:`ExtractionValidationError` on the first violation. Nothing is
    written by this function.
    """
    if len(output.entities) > MAX_ENTITIES:
        raise ExtractionValidationError(
            f"too many entities ({len(output.entities)} > {MAX_ENTITIES})",
            details={"count": len(output.entities), "max": MAX_ENTITIES},
        )
    if len(output.aliases) > MAX_ALIASES:
        raise ExtractionValidationError(
            f"too many aliases ({len(output.aliases)} > {MAX_ALIASES})",
            details={"count": len(output.aliases), "max": MAX_ALIASES},
        )
    if len(output.relationships) > MAX_RELATIONSHIPS:
        raise ExtractionValidationError(
            f"too many relationships ({len(output.relationships)} > {MAX_RELATIONSHIPS})",
            details={"count": len(output.relationships), "max": MAX_RELATIONSHIPS},
        )

    evidence_plan = _resolve_evidence(output, content)
    evidence_keys = {item.key for item in evidence_plan}

    _collect_keys(output.entities, "entities")
    _collect_keys(output.aliases, "aliases")
    _collect_keys(output.relationships, "relationships")

    known_ids = frozenset(known_entity_ids or ())
    entity_plan: List[PlanEntity] = []
    for item in output.entities:
        key = item.key.strip()
        existing_entity_id = None
        if isinstance(item.existing_entity_id, str) and item.existing_entity_id.strip():
            existing_entity_id = item.existing_entity_id.strip()
            if existing_entity_id not in known_ids:
                raise ExtractionValidationError(
                    f"entity {key} references an unknown confirmed entity id: {existing_entity_id}",
                    details={"entity_key": key, "existing_entity_id": existing_entity_id},
                )
        entity_plan.append(
            PlanEntity(
                key=key,
                name=_require_text(item.name, f"entity {key} name", max_length=MAX_NAME_LENGTH),
                entity_type=item.entity_type,
                description=_optional_text(
                    item.description, f"entity {key} description", max_length=MAX_DESCRIPTION_LENGTH
                ),
                confidence=item.confidence,
                evidence_keys=_validate_evidence_refs(item.evidence_keys, evidence_keys, "entity", key),
                existing_entity_id=existing_entity_id,
            )
        )
    entity_keys = {item.key for item in entity_plan}

    alias_plan: List[PlanAlias] = []
    for item in output.aliases:
        key = item.key.strip()
        entity_key = item.entity_key.strip() if isinstance(item.entity_key, str) else ""
        if entity_key not in entity_keys:
            raise ExtractionValidationError(
                f"alias {key} references unknown entity: {item.entity_key}",
                details={"alias_key": key, "entity_key": item.entity_key},
            )
        alias_plan.append(
            PlanAlias(
                key=key,
                entity_key=entity_key,
                alias_text=_require_text(item.alias_text, f"alias {key} alias_text", max_length=MAX_NAME_LENGTH),
                alias_type=item.alias_type,
                description=_optional_text(
                    item.description, f"alias {key} description", max_length=MAX_DESCRIPTION_LENGTH
                ),
                evidence_keys=_validate_evidence_refs(item.evidence_keys, evidence_keys, "alias", key),
            )
        )

    relationship_plan: List[PlanRelationship] = []
    for item in output.relationships:
        key = item.key.strip()
        source_key = item.source_entity_key.strip() if isinstance(item.source_entity_key, str) else ""
        target_key = item.target_entity_key.strip() if isinstance(item.target_entity_key, str) else ""
        for endpoint, endpoint_label in ((source_key, "source_entity_key"), (target_key, "target_entity_key")):
            if endpoint not in entity_keys:
                raise ExtractionValidationError(
                    f"relationship {key} {endpoint_label} references unknown entity: {endpoint}",
                    details={"relationship_key": key, endpoint_label: endpoint},
                )
        if source_key == target_key:
            raise ExtractionValidationError(
                f"relationship {key} connects an entity to itself", details={"relationship_key": key}
            )
        relationship_plan.append(
            PlanRelationship(
                key=key,
                source_entity_key=source_key,
                target_entity_key=target_key,
                relationship_type=_require_text(
                    item.relationship_type,
                    f"relationship {key} relationship_type",
                    max_length=MAX_RELATIONSHIP_TYPE_LENGTH,
                ),
                description=_optional_text(
                    item.description, f"relationship {key} description", max_length=MAX_DESCRIPTION_LENGTH
                ),
                is_directed=bool(item.is_directed),
                confidence=item.confidence,
                evidence_keys=_validate_evidence_refs(item.evidence_keys, evidence_keys, "relationship", key),
            )
        )

    return ExtractionPlan(
        evidence=evidence_plan,
        entities=entity_plan,
        aliases=alias_plan,
        relationships=relationship_plan,
    )


def extraction_plan_stats(plan: ExtractionPlan) -> Dict[str, int]:
    """Small observability helper for logs / execution results."""
    return {
        "evidence": len(plan.evidence),
        "entities": len(plan.entities),
        "aliases": len(plan.aliases),
        "relationships": len(plan.relationships),
    }
