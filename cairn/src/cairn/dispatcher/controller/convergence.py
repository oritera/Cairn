from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from cairn.dispatcher.controller.policy import in_scope, technique_allowed, technique_weight
from cairn.server.state_models import CoverageSummary, EngagementPolicy, SystemState

Decision = Literal["probe", "wait", "converged", "stalled", "empty"]


@dataclass(frozen=True, slots=True)
class Assessment:
    decision: Decision
    reason: str


def policy_coverage_summary(state: SystemState, policy: EngagementPolicy) -> CoverageSummary:
    """Summarize only coverage cells allowed by the current engagement policy."""
    entities_by_id = {e.id: e for e in state.entities}
    counts = dict.fromkeys(
        ("untested", "queued", "testing", "vulnerable", "not_vulnerable", "error"), 0
    )
    for cell in state.coverage:
        entity = entities_by_id.get(cell.target_entity_id)
        if entity is None:
            continue
        if not in_scope(policy, entity.name) or not technique_allowed(policy, cell.technique):
            continue
        if technique_weight(policy, cell.technique) <= 0:
            continue
        counts[cell.status] = counts.get(cell.status, 0) + 1
    return CoverageSummary(total=sum(counts.values()), **counts)


def assess(
    summary: CoverageSummary,
    *,
    threshold: float,
    plannable: int,
    in_flight: int,
    urgent_plannable: int = 0,
) -> Assessment:
    """Decide the Controller's next move for one project.

    Converged means the explored share reached the threshold (with no urgent follow-ups pending),
    or no cell the policy allows is left to probe; either way only once nothing is in flight.
    """
    ratio = summary.explored_ratio
    if summary.total == 0:
        if in_flight:
            return Assessment("wait", "coverage map empty, probes in flight")
        return Assessment("empty", "coverage map empty")
    if urgent_plannable:
        return Assessment("probe", f"{urgent_plannable} urgent follow-up probe(s) pending")
    if ratio < threshold and plannable:
        return Assessment("probe", f"explored {ratio:.0%} < {threshold:.0%}")
    if in_flight:
        return Assessment("wait", f"explored {ratio:.0%}, waiting on {in_flight} probe(s)")
    if ratio >= threshold:
        return Assessment("converged", f"explored {ratio:.0%} >= {threshold:.0%}")
    if summary.error > 0:
        return Assessment(
            "stalled",
            f"explored {ratio:.0%} < {threshold:.0%}, {summary.error} errored cell(s), no probe left within policy",
        )
    return Assessment("converged", f"explored {ratio:.0%}, no probe left within policy")


def completion_report(state: SystemState, summary: CoverageSummary, reason: str) -> tuple[str, list[str]]:
    """Completion description plus the fact ids it rests on (vulnerable findings first)."""
    names = {entity.id: f"{entity.entity_type} {entity.name}" for entity in state.entities}
    findings = [cell for cell in state.coverage if cell.status == "vulnerable"]
    lines = [
        f"Coverage converged: {reason}.",
        f"{summary.total} cells: {summary.vulnerable} vulnerable, "
        f"{summary.not_vulnerable} not vulnerable, {summary.error} errored, "
        f"{summary.untested} untested.",
    ]
    for cell in findings:
        detail = f": {cell.result_summary}" if cell.result_summary else ""
        identity = f" (as {cell.identity_id})" if cell.identity_id != "anonymous" else ""
        lines.append(
            f"- {cell.technique}{identity} on {names.get(cell.target_entity_id, cell.target_entity_id)}{detail}"
        )
    sources = [cell.source_fact_id for cell in findings if cell.source_fact_id]
    if not sources:
        sources = [
            cell.source_fact_id
            for cell in state.coverage
            if cell.source_fact_id and cell.status == "not_vulnerable"
        ][:10]
    return "\n".join(lines), list(dict.fromkeys(sources)) or ["origin"]
