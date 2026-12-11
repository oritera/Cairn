from __future__ import annotations

import json
from importlib import resources
from typing import Any

from cairn.server.state_models import Entity, SystemState


def load_prompt(group: str, name: str) -> str:
    return resources.files("cairn.dispatcher.prompts").joinpath(group).joinpath(name).read_text(encoding="utf-8")


def render_prompt(template: str, replacements: dict[str, str]) -> str:
    text = template
    for key, value in replacements.items():
        text = text.replace("{" + key + "}", value)
    return text


def format_fact_ids(fact_ids: list[str]) -> str:
    return format_json_block(fact_ids)


def format_open_intents(intents: list[dict[str, Any]]) -> str:
    return format_json_block(intents)


def format_hints(hints: list[dict[str, Any]]) -> str:
    return format_json_block(hints)


def format_json_block(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def probe_prompt_replacements(
    target: Entity,
    technique: str,
    guidance: str,
    state: SystemState,
    *,
    identity_id: str = "anonymous",
) -> dict[str, str]:
    """Prompt context for one probe: target, identity, neighbours, credentials, and prior coverage."""
    neighbour_ids: dict[str, str] = {}
    for relation in state.relations:
        if relation.from_entity_id == target.id:
            neighbour_ids[relation.to_entity_id] = relation.relation_type
        elif relation.to_entity_id == target.id:
            neighbour_ids[relation.from_entity_id] = f"{relation.relation_type} (inverse)"
    neighbours = [
        {
            "id": e.id,
            "type": e.entity_type,
            "name": e.name,
            "relation": neighbour_ids[e.id],
            "attributes": e.attributes,
        }
        for e in state.entities
        if e.id in neighbour_ids
    ]
    credentials = [
        {"id": e.id, "name": e.name, "attributes": e.attributes}
        for e in state.entities
        if e.entity_type == "credential"
    ]
    active_identity: dict[str, Any] = {"id": identity_id}
    if identity_id != "anonymous":
        cred = next((e for e in state.entities if e.id == identity_id), None)
        if cred is not None:
            active_identity = {"id": cred.id, "name": cred.name, "attributes": cred.attributes}
    tested = [
        {
            "technique": c.technique,
            "identity_id": c.identity_id,
            "status": c.status,
            "details": c.result_summary,
        }
        for c in state.coverage
        if c.target_entity_id == target.id
        and not (c.technique == technique and c.identity_id == identity_id)
        and c.status != "untested"
    ]
    target_view = {"id": target.id, "type": target.entity_type, "name": target.name}
    target_text = format_json_block({**target_view, "attributes": target.attributes})
    known = format_json_block(
        {
            "active_identity": active_identity,
            "known_credentials": credentials,
            "related_entities": neighbours,
            "results_on_target": tested,
        }
    )
    return {
        "target_json": json.dumps(target_view, ensure_ascii=False),
        "target": target_text,
        "technique": technique,
        "guidance": guidance,
        "known_state": known,
    }
