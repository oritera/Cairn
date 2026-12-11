from __future__ import annotations

from fnmatch import fnmatchcase

from cairn.server.state_models import EngagementPolicy


def technique_category(technique_id: str) -> str:
    return technique_id.split("/", 1)[0]


def in_scope(policy: EngagementPolicy, entity_name: str) -> bool:
    if not policy.scope:
        return True
    name = entity_name.lower()
    return any(fnmatchcase(name, pattern.lower()) for pattern in policy.scope)


def technique_allowed(policy: EngagementPolicy, technique_id: str) -> bool:
    if technique_id in policy.blocked_techniques:
        return False
    if policy.allowed_categories is None:
        return True
    return technique_category(technique_id) in policy.allowed_categories


def technique_weight(policy: EngagementPolicy, technique_id: str) -> float:
    """Multiplier from policy weights; an exact technique id wins over its category."""
    if technique_id in policy.weights:
        return policy.weights[technique_id]
    return policy.weights.get(technique_category(technique_id), 1.0)
