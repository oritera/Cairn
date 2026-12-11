from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass

from cairn.dispatcher.controller.policy import in_scope, technique_allowed, technique_weight
from cairn.dispatcher.controller.techniques import TECHNIQUE_REGISTRY
from cairn.dispatcher.observer.extractor import IPV4_RE, URL_RE, normalize_endpoint_url
from cairn.server.state_models import CoverageCell, EngagementPolicy, Entity

HINT_BOOST = 1.5
CIDR_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}/\d{1,2}\b")
DOMAIN_RE = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\b", re.IGNORECASE)
NON_DOMAIN_EXTENSIONS = frozenset({
    "bak", "cfg", "conf", "cpp", "css", "csv", "dll", "env", "exe", "gif", "gz", "htm", "html",
    "ini", "java", "jpeg", "jpg", "js", "json", "log", "md", "pdf", "php", "png", "py", "rb",
    "rs", "sh", "so", "sql", "svg", "tar", "toml", "ts", "txt", "xml", "yaml", "yml", "zip",
})

ProbeKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class ProbeCommand:
    """One control command: apply a technique to a single entity under an identity."""

    target: Entity
    technique: str
    guidance: str
    priority: float
    identity_id: str = "anonymous"
    identity: Entity | None = None

    @property
    def key(self) -> ProbeKey:
        return (self.target.id, self.technique, self.identity_id)

    @property
    def intent_description(self) -> str:
        if self.identity_id != "anonymous":
            return f"[probe {self.technique} as {self.identity_id}] {self.target.entity_type} {self.target.name}"
        return f"[probe {self.technique}] {self.target.entity_type} {self.target.name}"


def plan_probes(
    gaps: list[CoverageCell],
    entities: list[Entity],
    policy: EngagementPolicy,
    hints: list[str],
    in_flight: set[ProbeKey],
    limit: int,
) -> list[ProbeCommand]:
    """Rank untested coverage cells into probe commands.

    Score is the cell priority scaled by policy weight and boosted when a human hint mentions the
    entity, the technique or its category. Cells outside scope, blocked by policy, scored zero or
    already in flight are skipped.
    """
    if limit <= 0:
        return []
    by_id = {entity.id: entity for entity in entities}
    hint_text = "\n".join(hints).lower()
    commands: list[ProbeCommand] = []
    for cell in gaps:
        entity = by_id.get(cell.target_entity_id)
        if entity is None or (entity.id, cell.technique, cell.identity_id) in in_flight:
            continue
        if not in_scope(policy, entity.name) or not technique_allowed(policy, cell.technique):
            continue
        score = cell.priority * technique_weight(policy, cell.technique)
        score *= _hint_boost(hint_text, entity, cell.technique)
        if score <= 0:
            continue
        identity = by_id.get(cell.identity_id) if cell.identity_id != "anonymous" else None
        commands.append(
            ProbeCommand(
                entity,
                cell.technique,
                _guidance(cell.technique),
                score,
                identity_id=cell.identity_id,
                identity=identity,
            )
        )
    commands.sort(key=lambda c: (-c.priority, c.target.id, c.technique, c.identity_id))
    return commands[:limit]


def _hint_boost(hint_text: str, entity: Entity, technique: str) -> float:
    if not hint_text:
        return 1.0
    category = technique.split("/", 1)[0]
    mentioned = (
        entity.name.lower() in hint_text
        or technique in hint_text
        or re.search(rf"\b{re.escape(category)}\b", hint_text) is not None
    )
    return HINT_BOOST if mentioned else 1.0


def _guidance(technique: str) -> str:
    known = TECHNIQUE_REGISTRY.get(technique)
    if known is None:
        return f"Apply {technique} to the target."
    return known.guidance


def origin_entities(origin: str) -> list[tuple[str, str]]:
    """Entities a human named in the project origin, used to seed an empty System State."""
    found: list[tuple[str, str]] = []
    for match in CIDR_RE.finditer(origin):
        try:
            found.append(("network", str(ipaddress.ip_network(match.group(0), strict=False))))
        except ValueError:
            continue
    remaining = CIDR_RE.sub(" ", origin)
    urls = [normalize_endpoint_url(m.group(0)) for m in URL_RE.finditer(remaining)]
    found.extend(("endpoint", url) for url in urls)
    remaining = URL_RE.sub(" ", remaining)
    found.extend(("host", m.group(0)) for m in IPV4_RE.finditer(remaining))
    remaining = IPV4_RE.sub(" ", remaining)
    for match in DOMAIN_RE.finditer(remaining):
        domain = match.group(0).lower()
        tld = domain.rsplit(".", 1)[-1]
        if tld in NON_DOMAIN_EXTENSIONS:
            continue
        found.append(("domain", domain))
    return list(dict.fromkeys(found))
