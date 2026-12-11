from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from cairn.dispatcher.observer.extractor import (
    EntityKey,
    EntityObservation,
    ExtractedObservation,
    RelationObservation,
    TechniqueResult,
)
from cairn.server.state_models import SystemState

MIN_ENTITY_CONFIDENCE = 0.3


@dataclass(slots=True)
class Innovation:
    kind: str
    entity_key: EntityKey | None = None
    entity_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class InnovationReport:
    innovations: list[Innovation] = field(default_factory=list)
    suppressed: list[str] = field(default_factory=list)


def detect_innovations(
    extracted: ExtractedObservation,
    state: SystemState,
    *,
    default_target_id: str | None = None,
    default_identity_id: str = "anonymous",
) -> InnovationReport:
    """Keep only what changes the state estimate.

    Repeats of known entities, attributes and relations are dropped. Coverage results are
    monotonic: a negative or failed result never overrides a recorded vulnerability, and an
    error never overrides a conclusive result.
    """
    report = InnovationReport()
    ids_by_key = {(e.entity_type, e.name): e.id for e in state.entities}
    keys_by_id = {e.id: (e.entity_type, e.name) for e in state.entities}
    attributes_by_key = {(e.entity_type, e.name): e.attributes for e in state.entities}

    observed_keys = _detect_entities(extracted.entities, ids_by_key, attributes_by_key, report)
    known_keys = set(ids_by_key) | observed_keys
    _detect_relations(extracted.relations, state, ids_by_key, known_keys, report)
    status_by_cell = {
        (c.target_entity_id, c.technique, c.identity_id): c.status for c in state.coverage
    }
    for result in extracted.techniques:
        target = _resolve_target(result, ids_by_key, keys_by_id, observed_keys, default_target_id)
        if target is None:
            report.suppressed.append(f"technique {result.technique}: unresolved target")
            continue
        identity_id = result.identity_id or default_identity_id
        _detect_coverage(result, target, identity_id, status_by_cell, report)
    return report


def _detect_entities(
    entities: list[EntityObservation],
    ids_by_key: dict[EntityKey, str],
    attributes_by_key: dict[EntityKey, dict[str, Any]],
    report: InnovationReport,
) -> set[EntityKey]:
    merged: dict[EntityKey, EntityObservation] = {}
    for entity in entities:
        if entity.confidence < MIN_ENTITY_CONFIDENCE:
            report.suppressed.append(f"entity {entity.key}: confidence {entity.confidence}")
            continue
        existing = merged.get(entity.key)
        if existing is None:
            merged[entity.key] = EntityObservation(
                entity.entity_type, entity.name, dict(entity.attributes), entity.confidence
            )
        else:
            existing.attributes.update(entity.attributes)
            existing.confidence = max(existing.confidence, entity.confidence)

    for key, entity in merged.items():
        known_attributes = attributes_by_key.get(key)
        details = {"attributes": entity.attributes, "confidence": entity.confidence}
        if known_attributes is None:
            report.innovations.append(Innovation("new_entity", key, None, details))
            continue
        diff = {k: v for k, v in entity.attributes.items() if known_attributes.get(k) != v}
        if diff:
            details["attributes"] = diff
            report.innovations.append(Innovation("attribute_update", key, ids_by_key[key], details))
    return set(merged)


def _detect_relations(
    relations: list[RelationObservation],
    state: SystemState,
    ids_by_key: dict[EntityKey, str],
    known_keys: set[EntityKey],
    report: InnovationReport,
) -> None:
    existing = {(r.from_entity_id, r.to_entity_id, r.relation_type) for r in state.relations}
    seen: set[tuple[EntityKey, EntityKey, str]] = set()
    for relation in relations:
        signature = (relation.source, relation.target, relation.relation_type)
        if signature in seen:
            continue
        seen.add(signature)
        if relation.source not in known_keys or relation.target not in known_keys:
            report.suppressed.append(f"relation {signature}: endpoint entity unknown")
            continue
        source_id = ids_by_key.get(relation.source)
        target_id = ids_by_key.get(relation.target)
        if (source_id, target_id, relation.relation_type) in existing:
            continue
        report.innovations.append(
            Innovation(
                "new_relation",
                details={
                    "from": list(relation.source),
                    "to": list(relation.target),
                    "relation_type": relation.relation_type,
                },
            )
        )


def _resolve_target(
    result: TechniqueResult,
    ids_by_key: dict[EntityKey, str],
    keys_by_id: dict[str, EntityKey],
    observed_keys: set[EntityKey],
    default_target_id: str | None,
) -> tuple[EntityKey, str | None] | None:
    if result.target_id is not None and result.target_id in keys_by_id:
        return keys_by_id[result.target_id], result.target_id
    if result.target_key is not None:
        if result.target_key in ids_by_key:
            return result.target_key, ids_by_key[result.target_key]
        if result.target_key in observed_keys:
            return result.target_key, None
    if default_target_id is not None and default_target_id in keys_by_id:
        return keys_by_id[default_target_id], default_target_id
    return None


def _detect_coverage(
    result: TechniqueResult,
    target: tuple[EntityKey, str | None],
    identity_id: str,
    status_by_cell: dict[tuple[str, str, str], str],
    report: InnovationReport,
) -> None:
    key, entity_id = target
    previous = status_by_cell.get((entity_id, result.technique, identity_id)) if entity_id else None
    label = f"technique {result.technique} on {key} ({identity_id})"
    if previous == "vulnerable":
        if result.result != "vulnerable":
            report.suppressed.append(f"{label}: {result.result} does not override vulnerable")
        return
    if previous == "not_vulnerable" and result.result != "vulnerable":
        if result.result == "error":
            report.suppressed.append(f"{label}: error does not override not_vulnerable")
        return
    kind = "new_vulnerability" if result.result == "vulnerable" else "coverage_update"
    report.innovations.append(
        Innovation(
            kind,
            key,
            entity_id,
            {
                "technique": result.technique,
                "identity_id": identity_id,
                "status": result.result,
                "details": result.details,
            },
        )
    )
