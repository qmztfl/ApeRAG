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

"""Cross-chapter confirmed-knowledge context for extraction (M2.7.3).

Pure selection/rendering half of the context feature: the repository loads the
candidate rows (only ``CONFIRMED`` entities with live, valid evidence) and this
module decides what actually enters the prompt.

Design rules:

- context is **identity help only** — it never becomes evidence, never confirms
  anything and never rewrites formal knowledge;
- only entities whose name (or a confirmed alias) literally occurs in the
  current chapter body are relevant, so the whole project knowledge base is
  never pasted into the prompt;
- hard caps on entities, relationships and characters keep the prompt bounded;
- every entity keeps its id so the model can *reference* a known entity, and an
  unknown / hallucinated id is rejected by plan validation, not silently bound;
- a name match alone still never merges entities: the model must opt in with
  ``existing_entity_id``, and ambiguous cases simply stay separate candidates.
"""

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

#: Repository scan bounds (how many confirmed rows are considered at all).
CONTEXT_ENTITY_SCAN_LIMIT = 200
CONTEXT_ALIAS_SCAN_LIMIT = 400
CONTEXT_RELATIONSHIP_SCAN_LIMIT = 200

#: Prompt bounds (how much of the scan result may be rendered).
MAX_CONTEXT_ENTITIES = 30
MAX_CONTEXT_RELATIONSHIPS = 40
MAX_CONTEXT_CHARS = 4000

CONTEXT_MODE_CONFIRMED = "confirmed"


@dataclass(frozen=True)
class ContextEntity:
    """One confirmed entity candidate for the prompt."""

    id: str
    name: str
    entity_type: str
    description: Optional[str] = None
    aliases: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ContextRelationship:
    """One confirmed relationship between two context entities."""

    source_entity_id: str
    target_entity_id: str
    relationship_type: str
    description: Optional[str] = None


@dataclass(frozen=True)
class KnowledgeContext:
    """The bounded, relevant slice of confirmed knowledge for one chapter."""

    entities: Tuple[ContextEntity, ...] = ()
    relationships: Tuple[ContextRelationship, ...] = ()
    truncated: bool = False

    @property
    def is_empty(self) -> bool:
        return not self.entities

    def known_entity_ids(self) -> frozenset:
        return frozenset(entity.id for entity in self.entities)

    def to_prompt_block(self) -> str:
        """Render the context block, or ``""`` when there is nothing to say."""
        if not self.entities:
            return ""
        lines = [
            "【已确认知识（仅用于识别实体身份，不是原文证据）】",
            "说明：以下内容来自本书此前已人工确认的知识，只能用来判断当前章节中的人物/组织是否"
            "与既有实体是同一个；不要把这些描述当作当前章节的原文，不要据此编造证据；"
            "仅凭同名不得认定同一人物，存在化名、转世、身份变化等歧义时请分别抽取为新的候选实体。",
        ]
        for entity in self.entities:
            parts = [
                f"实体ID={entity.id}",
                f"名称={entity.name}",
                f"类型={entity.entity_type}",
            ]
            if entity.aliases:
                parts.append("别名=" + "、".join(entity.aliases))
            if entity.description:
                parts.append(f"简介={entity.description}")
            lines.append("- " + "｜".join(parts))
        if self.relationships:
            lines.append("已确认关系：")
            for relationship in self.relationships:
                line = (
                    f"- {relationship.source_entity_id} --{relationship.relationship_type}--> "
                    f"{relationship.target_entity_id}"
                )
                if relationship.description:
                    line += f"｜说明={relationship.description}"
                lines.append(line)
        return "\n".join(lines)

    def to_metadata(self) -> Dict[str, object]:
        return {
            "mode": CONTEXT_MODE_CONFIRMED,
            "entities": len(self.entities),
            "relationships": len(self.relationships),
            "truncated": self.truncated,
        }


def _mentions(content: str, entity: ContextEntity) -> bool:
    if entity.name and entity.name in content:
        return True
    return any(alias and alias in content for alias in entity.aliases)


def _entity_cost(entity: ContextEntity) -> int:
    cost = len(entity.name) + len(entity.description or "")
    cost += sum(len(alias) for alias in entity.aliases)
    return cost


def select_knowledge_context(
    candidates: Sequence[ContextEntity],
    relationships: Sequence[ContextRelationship],
    content: str,
    *,
    max_entities: int = MAX_CONTEXT_ENTITIES,
    max_relationships: int = MAX_CONTEXT_RELATIONSHIPS,
    max_chars: int = MAX_CONTEXT_CHARS,
) -> KnowledgeContext:
    """Select the entities of ``candidates`` that occur in ``content``.

    Selection is deterministic (sorted by name, then id) so the same chapter and
    knowledge state always produce the same prompt. Relationships are kept only
    when *both* endpoints are selected, and the character budget stops the
    selection before the prompt becomes unbounded.
    """
    mentioned = sorted(
        (entity for entity in candidates if _mentions(content, entity)),
        key=lambda entity: (entity.name, entity.id),
    )
    truncated = len(mentioned) > max_entities

    selected: List[ContextEntity] = []
    used_chars = 0
    for entity in mentioned[:max_entities]:
        cost = _entity_cost(entity)
        if selected and used_chars + cost > max_chars:
            truncated = True
            break
        selected.append(entity)
        used_chars += cost

    selected_ids = {entity.id for entity in selected}
    relevant_relationships = [
        relationship
        for relationship in relationships
        if relationship.source_entity_id in selected_ids and relationship.target_entity_id in selected_ids
    ]
    relevant_relationships.sort(key=lambda item: (item.relationship_type, item.source_entity_id, item.target_entity_id))
    if len(relevant_relationships) > max_relationships:
        relevant_relationships = relevant_relationships[:max_relationships]
        truncated = True

    return KnowledgeContext(
        entities=tuple(selected),
        relationships=tuple(relevant_relationships),
        truncated=truncated,
    )


def build_context_candidates(entities: Iterable[object], aliases: Iterable[object]) -> List[ContextEntity]:
    """Turn confirmed ORM rows into pure context candidates.

    ``entities`` must already be filtered to confirmed / live / not merged rows
    with valid evidence by the repository; ``aliases`` are the confirmed,
    ACTIVE aliases of those entities.
    """
    alias_map: Dict[str, List[str]] = {}
    for alias in aliases:
        alias_map.setdefault(alias.entity_id, []).append(alias.alias_text)

    candidates: List[ContextEntity] = []
    for entity in entities:
        entity_type = getattr(entity.entity_type, "value", entity.entity_type)
        candidates.append(
            ContextEntity(
                id=entity.id,
                name=entity.name,
                entity_type=str(entity_type),
                description=entity.description,
                aliases=tuple(sorted(alias_map.get(entity.id, []))),
            )
        )
    return candidates


def build_context_relationships(rows: Iterable[object]) -> List[ContextRelationship]:
    """Turn confirmed relationship rows into pure context relationships."""
    return [
        ContextRelationship(
            source_entity_id=row.source_entity_id,
            target_entity_id=row.target_entity_id,
            relationship_type=row.relationship_type,
            description=row.description,
        )
        for row in rows
    ]
