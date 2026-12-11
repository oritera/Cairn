from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from cairn.dispatcher.output_parser import extract_json_object

ENTITY_TYPES = frozenset({"host", "service", "endpoint", "credential", "domain", "network"})
RESULT_ALIASES: dict[str, str] = {
    "vulnerable": "vulnerable",
    "vuln": "vulnerable",
    "exploitable": "vulnerable",
    "not_vulnerable": "not_vulnerable",
    "not vulnerable": "not_vulnerable",
    "safe": "not_vulnerable",
    "negative": "not_vulnerable",
    "error": "error",
    "inconclusive": "error",
}
TEXT_FALLBACK_CONFIDENCE = 0.5
IPV4_RE = re.compile(r"\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b")
URL_RE = re.compile(r"\bhttps?://[^\s\"'<>)\]]+", re.IGNORECASE)

EntityKey = tuple[str, str]


def normalize_endpoint_url(url: str) -> str:
    """Normalize an endpoint URL by trimming trailing punctuation, query strings, and fragments."""
    return url.strip().rstrip(".,;:").split("?", 1)[0].split("#", 1)[0]


@dataclass(slots=True)
class EntityObservation:
    entity_type: str
    name: str
    attributes: dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0

    @property
    def key(self) -> EntityKey:
        return (self.entity_type, self.name)


@dataclass(slots=True)
class RelationObservation:
    source: EntityKey
    target: EntityKey
    relation_type: str


@dataclass(slots=True)
class TechniqueResult:
    technique: str
    result: str
    details: str = ""
    target_id: str | None = None
    target_key: EntityKey | None = None
    identity_id: str | None = None


@dataclass(slots=True)
class ExtractedObservation:
    description: str
    entities: list[EntityObservation] = field(default_factory=list)
    relations: list[RelationObservation] = field(default_factory=list)
    techniques: list[TechniqueResult] = field(default_factory=list)
    follow_ups: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    structured: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def extract_observation(raw_text: str) -> ExtractedObservation:
    """Turn raw worker output into a structured observation.

    Structured v2 payloads are read field by field; legacy ``{description}`` payloads and
    free text fall back to pattern extraction from the description with reduced confidence.
    """
    try:
        payload = extract_json_object(raw_text)
    except ValueError:
        return _from_text(raw_text.strip())
    data = _unwrap(payload)
    description = _description(data) or raw_text.strip()
    structured_keys = {"entities", "relations", "techniques_applied"}
    if not structured_keys & set(data):
        return _from_text(description)

    observation = ExtractedObservation(description=description, structured=True)
    for item in _list(data, "entities", observation.warnings):
        _add_entity(observation, item)
    for item in _list(data, "relations", observation.warnings):
        _add_relation(observation, item)
    for item in _list(data, "techniques_applied", observation.warnings):
        _add_technique(observation, item)
    for item in _list(data, "follow_up_suggestions", observation.warnings):
        if isinstance(item, str) and item.strip():
            observation.follow_ups.append(item.strip())
    return observation


def _unwrap(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if payload.get("accepted") is True and isinstance(data, dict):
        return data
    return payload


def _description(data: dict[str, Any]) -> str:
    description = data.get("description")
    if isinstance(description, str):
        return description.strip()
    fact = data.get("fact")
    if isinstance(fact, dict) and isinstance(fact.get("description"), str):
        return fact["description"].strip()
    return ""


def _list(data: dict[str, Any], key: str, warnings: list[str]) -> list[Any]:
    value = data.get(key, [])
    if isinstance(value, list):
        return value
    warnings.append(f"{key} is not a list")
    return []


def _entity_key(value: Any) -> EntityKey | None:
    if not isinstance(value, dict):
        return None
    entity_type = value.get("type") or value.get("entity_type")
    name = value.get("name")
    if entity_type not in ENTITY_TYPES or not isinstance(name, str) or not name.strip():
        return None
    clean = name.strip()
    if entity_type == "endpoint" and clean.lower().startswith(("http://", "https://")):
        clean = normalize_endpoint_url(clean)
    return (entity_type, clean)


def _add_entity(observation: ExtractedObservation, item: Any) -> None:
    key = _entity_key(item)
    if key is None:
        observation.warnings.append(f"skipped malformed entity {item!r:.120}")
        return
    attributes = item.get("attributes", {})
    confidence = item.get("confidence", 1.0)
    if not isinstance(attributes, dict):
        attributes = {}
    if not isinstance(confidence, (int, float)) or not 0.0 <= confidence <= 1.0:
        confidence = 1.0
    observation.entities.append(EntityObservation(key[0], key[1], attributes, float(confidence)))


def _add_relation(observation: ExtractedObservation, item: Any) -> None:
    if not isinstance(item, dict):
        observation.warnings.append(f"skipped malformed relation {item!r:.120}")
        return
    source = _entity_key(item.get("from"))
    target = _entity_key(item.get("to"))
    relation_type = item.get("relation_type") or item.get("type")
    if source is None or target is None or not isinstance(relation_type, str):
        observation.warnings.append(f"skipped malformed relation {item!r:.120}")
        return
    observation.relations.append(RelationObservation(source, target, relation_type))


def _add_technique(observation: ExtractedObservation, item: Any) -> None:
    if not isinstance(item, dict):
        observation.warnings.append(f"skipped malformed technique {item!r:.120}")
        return
    technique = item.get("technique")
    result = RESULT_ALIASES.get(str(item.get("result", "")).strip().lower())
    if not isinstance(technique, str) or not technique.strip() or result is None:
        observation.warnings.append(f"skipped malformed technique {item!r:.120}")
        return
    target = item.get("target")
    details = item.get("details", "")
    raw_identity = item.get("identity_id") or item.get("identity")
    identity_id = raw_identity.strip() if isinstance(raw_identity, str) and raw_identity.strip() else None
    observation.techniques.append(
        TechniqueResult(
            technique=technique.strip(),
            result=result,
            details=details if isinstance(details, str) else str(details),
            target_id=target if isinstance(target, str) and target else None,
            target_key=_entity_key(target),
            identity_id=identity_id,
        )
    )


def _from_text(text: str) -> ExtractedObservation:
    observation = ExtractedObservation(description=text)
    seen: set[EntityKey] = set()
    for match in URL_RE.finditer(text):
        url = normalize_endpoint_url(match.group(0))
        _add_text_entity(observation, seen, "endpoint", url)
    for match in IPV4_RE.finditer(text):
        _add_text_entity(observation, seen, "host", match.group(0))
    return observation


def _add_text_entity(
    observation: ExtractedObservation, seen: set[EntityKey], entity_type: str, name: str
) -> None:
    if (entity_type, name) in seen:
        return
    seen.add((entity_type, name))
    observation.entities.append(
        EntityObservation(entity_type, name, {}, TEXT_FALLBACK_CONFIDENCE)
    )
