from __future__ import annotations

import json

import pytest

from cairn.dispatcher.config import DispatchConfig, validate_prompt_resources
from cairn.dispatcher.contracts import validate_probe_payload
from cairn.dispatcher.controller.convergence import assess, completion_report, policy_coverage_summary
from cairn.dispatcher.controller.planner import origin_entities, plan_probes
from cairn.dispatcher.controller.techniques import applicable_techniques, coverage_seed
from cairn.dispatcher.prompting import load_prompt, probe_prompt_replacements, render_prompt
from cairn.server.state_models import (
    CoverageCell,
    CoverageSummary,
    EngagementPolicy,
    Entity,
    EntityRelation,
    SystemState,
)

NOW = "2026-01-01T00:00:00Z"


def _entity(entity_id: str, entity_type: str, name: str) -> Entity:
    return Entity(id=entity_id, entity_type=entity_type, name=name, created_at=NOW, updated_at=NOW)


def _cell(entity_id: str, technique: str, priority: float = 0.5, status: str = "untested") -> CoverageCell:
    return CoverageCell(
        target_entity_id=entity_id, technique=technique, status=status, priority=priority, updated_at=NOW
    )


def _summary(**counts: int) -> CoverageSummary:
    base = dict.fromkeys(("untested", "queued", "testing", "vulnerable", "not_vulnerable", "error"), 0)
    base.update(counts)
    return CoverageSummary(total=sum(base.values()), **base)


ENTITIES = [_entity("e001", "endpoint", "https://app.test/login"), _entity("e002", "host", "10.0.0.5")]


# --- planner ---


def test_plan_orders_by_priority_and_respects_limit() -> None:
    gaps = [_cell("e001", "web/xss", 0.4), _cell("e001", "web/sqli", 0.6), _cell("e002", "recon/port_scan", 0.9)]
    commands = plan_probes(gaps, ENTITIES, EngagementPolicy(), [], set(), limit=2)
    assert [c.key for c in commands] == [
        ("e002", "recon/port_scan", "anonymous"),
        ("e001", "web/sqli", "anonymous"),
    ]
    assert commands[0].intent_description == "[probe recon/port_scan] host 10.0.0.5"
    assert "TCP ports" in commands[0].guidance


def test_plan_skips_in_flight_unknown_entities_and_zero_limit() -> None:
    gaps = [_cell("e001", "web/sqli"), _cell("e999", "web/sqli")]
    assert plan_probes(gaps, ENTITIES, EngagementPolicy(), [], {("e001", "web/sqli", "anonymous")}, limit=5) == []
    assert plan_probes(gaps, ENTITIES, EngagementPolicy(), [], set(), limit=0) == []


def test_policy_scope_categories_blocks_and_weights() -> None:
    gaps = [_cell("e001", "web/sqli", 0.5), _cell("e001", "web/xss", 0.5), _cell("e002", "recon/port_scan", 0.5)]
    scoped = EngagementPolicy(scope=["https://APP.test/*"])
    assert {c.target.id for c in plan_probes(gaps, ENTITIES, scoped, [], set(), 9)} == {"e001"}

    recon_only = EngagementPolicy(allowed_categories=["recon"])
    assert [c.technique for c in plan_probes(gaps, ENTITIES, recon_only, [], set(), 9)] == ["recon/port_scan"]

    blocked = EngagementPolicy(blocked_techniques=["web/xss"])
    assert "web/xss" not in {c.technique for c in plan_probes(gaps, ENTITIES, blocked, [], set(), 9)}

    weighted = EngagementPolicy(weights={"web": 2.0, "web/xss": 0.0})
    commands = plan_probes(gaps, ENTITIES, weighted, [], set(), 9)
    assert [c.technique for c in commands] == ["web/sqli", "recon/port_scan"]
    assert commands[0].priority == pytest.approx(1.0)


def test_hint_mentioning_entity_or_category_boosts_priority() -> None:
    gaps = [_cell("e001", "web/sqli", 0.5), _cell("e002", "recon/port_scan", 0.6)]
    commands = plan_probes(gaps, ENTITIES, EngagementPolicy(), ["Focus on the LOGIN page https://app.test/login"], set(), 9)
    assert commands[0].target.id == "e001"
    commands = plan_probes(gaps, ENTITIES, EngagementPolicy(), ["try web attacks"], set(), 9)
    assert commands[0].priority == pytest.approx(0.75)
    # Substring inside another word ("website") must not match category "web"
    commands = plan_probes(gaps, ENTITIES, EngagementPolicy(), ["inspect the website"], set(), 9)
    assert commands[0].target.id == "e002"
    assert commands[1].priority == pytest.approx(0.5)


def test_unknown_technique_gets_generic_guidance() -> None:
    [command] = plan_probes([_cell("e001", "custom/thing")], ENTITIES, EngagementPolicy(), [], set(), 1)
    assert command.guidance == "Apply custom/thing to the target."


def test_origin_entities() -> None:
    origin = (
        "Assess 10.0.0.0/24, https://app.example.com/login?next=/home#top. and 192.168.1.10; "
        "also Example.org (ignore index.php and config.yaml)"
    )
    assert origin_entities(origin) == [
        ("network", "10.0.0.0/24"),
        ("endpoint", "https://app.example.com/login"),
        ("host", "192.168.1.10"),
        ("domain", "example.org"),
    ]
    assert origin_entities("start") == []


def test_coverage_seed_scales_by_confidence() -> None:
    cells = coverage_seed("e001", "host", 0.5)
    assert [c["technique"] for c in cells] == [t.id for t in applicable_techniques("host")]
    assert cells[0]["priority"] == pytest.approx(0.45)
    assert coverage_seed("e001", "toaster", 1.0) == []


# --- convergence ---


@pytest.mark.parametrize(
    ("summary", "plannable", "in_flight", "decision"),
    [
        (_summary(), 0, 0, "empty"),
        (_summary(), 0, 1, "wait"),
        (_summary(untested=4), 2, 0, "probe"),
        (_summary(untested=3, testing=1), 0, 1, "wait"),
        (_summary(untested=1, not_vulnerable=9), 1, 0, "converged"),
        (_summary(untested=1, not_vulnerable=9), 1, 1, "wait"),
        (_summary(untested=5, not_vulnerable=5), 0, 0, "converged"),
        (_summary(untested=5, error=5), 0, 0, "stalled"),
        (_summary(error=10), 0, 0, "stalled"),
    ],
)
def test_assess(summary: CoverageSummary, plannable: int, in_flight: int, decision: str) -> None:
    assert assess(summary, threshold=0.9, plannable=plannable, in_flight=in_flight).decision == decision


def test_explored_ratio_excludes_errors() -> None:
    assert _summary(vulnerable=1, not_vulnerable=1, error=8).explored_ratio == pytest.approx(0.2)


def test_assess_probes_urgent_follow_ups_even_above_threshold() -> None:
    summary = _summary(not_vulnerable=19, untested=1)
    assert assess(summary, threshold=0.9, plannable=1, in_flight=0, urgent_plannable=1).decision == "probe"


def test_policy_coverage_summary_ignores_out_of_policy_cells() -> None:
    state = SystemState(
        entities=ENTITIES,
        relations=[],
        coverage=[
            _cell("e001", "web/sqli", status="untested"),
            _cell("e001", "web/xss", status="not_vulnerable"),
            _cell("e002", "recon/port_scan", status="not_vulnerable"),
        ],
    )
    scoped = policy_coverage_summary(state, EngagementPolicy(allowed_categories=["recon"]))
    assert scoped.total == 1
    assert scoped.not_vulnerable == 1
    assert scoped.explored_ratio == pytest.approx(1.0)


def test_completion_report_cites_vulnerabilities() -> None:
    vulnerable = _cell("e001", "web/sqli", status="vulnerable").model_copy(
        update={"source_fact_id": "f003", "result_summary": "id param"}
    )
    clean = _cell("e002", "recon/port_scan", status="not_vulnerable").model_copy(update={"source_fact_id": "f001"})
    state = SystemState(entities=ENTITIES, relations=[], coverage=[vulnerable, clean])
    description, sources = completion_report(state, _summary(vulnerable=1, not_vulnerable=1), "done")
    assert "web/sqli on endpoint https://app.test/login: id param" in description
    assert sources == ["f003"]

    state = SystemState(entities=ENTITIES, relations=[], coverage=[clean])
    assert completion_report(state, _summary(not_vulnerable=1), "done")[1] == ["f001"]
    state = SystemState(entities=ENTITIES, relations=[], coverage=[])
    assert completion_report(state, _summary(), "done")[1] == ["origin"]


# --- probe contract and prompt ---


def test_validate_probe_payload() -> None:
    assert validate_probe_payload({"accepted": False}) == ("rejected", None)
    assert validate_probe_payload({"accepted": True, "data": {"description": " x "}}) == ("fact", "x")
    assert validate_probe_payload({"description": "y", "techniques_applied": []}) == ("fact", "y")
    with pytest.raises(ValueError):
        validate_probe_payload({"description": "bare"})
    with pytest.raises(ValueError):
        validate_probe_payload({"accepted": True, "data": {"description": ""}})


def test_probe_prompt_shows_neighbours_credentials_and_prior_results() -> None:
    target = ENTITIES[0]
    cred = _entity("e004", "credential", "alice@app.test")
    state = SystemState(
        entities=ENTITIES + [_entity("e003", "domain", "unrelated.test"), cred],
        relations=[EntityRelation(from_entity_id="e001", to_entity_id="e002", relation_type="served_by", created_at=NOW)],
        coverage=[
            _cell("e001", "web/xss", status="not_vulnerable"),
            _cell("e001", "web/sqli", status="not_vulnerable"),
            CoverageCell(
                target_entity_id="e001", technique="web/sqli", identity_id="e004", status="testing", updated_at=NOW
            ),
            _cell("e001", "web/ssrf"),
        ],
    )
    replacements = probe_prompt_replacements(target, "web/sqli", "do it", state, identity_id="e004")
    known = json.loads(replacements["known_state"])
    assert known["active_identity"]["id"] == "e004"
    assert [c["id"] for c in known["known_credentials"]] == ["e004"]
    assert [n["id"] for n in known["related_entities"]] == ["e002"]
    assert [(r["technique"], r["identity_id"]) for r in known["results_on_target"]] == [
        ("web/xss", "anonymous"),
        ("web/sqli", "anonymous"),
    ]

    for group in ("default", "mock"):
        rendered = render_prompt(load_prompt(group, "probe.md"), replacements)
        assert "{" + "technique}" not in rendered
    mock = json.loads(render_prompt(load_prompt("mock", "probe.md"), replacements))
    assert mock["target"]["id"] == "e001"


# --- config ---


def _config_data(mode: str, *, probe_task: bool = True, probe_worker: bool = True) -> dict:
    data = {
        "server": "http://x",
        "runtime": {
            "interval": 1, "max_workers": 1, "max_running_projects": 1, "max_project_workers": 1,
            "healthcheck_timeout": 1, "prompt_group": "mock", "execution": "local", "dispatch_mode": mode,
        },
        "tasks": {
            "bootstrap": {"timeout": 1, "conclude_timeout": 1},
            "reason": {"timeout": 1},
            "explore": {"timeout": 1, "conclude_timeout": 1},
        },
        "workers": [
            {"name": "w", "type": "mock", "task_types": ["probe"] if probe_worker else ["explore"],
             "max_running": 1, "priority": 0}
        ],
    }
    if probe_task:
        data["tasks"]["probe"] = {"timeout": 1, "conclude_timeout": 1}
    return data


def test_v2_config_requires_probe_task_and_worker() -> None:
    assert DispatchConfig.model_validate(_config_data("v2")).runtime.observer_active
    assert not DispatchConfig.model_validate(_config_data("v1", probe_task=False)).runtime.observer_active
    with pytest.raises(ValueError, match="tasks.probe"):
        DispatchConfig.model_validate(_config_data("hybrid", probe_task=False))
    with pytest.raises(ValueError, match="task_types probe"):
        DispatchConfig.model_validate(_config_data("v2", probe_worker=False))


def test_probe_prompts_validate_for_shipped_groups() -> None:
    validate_prompt_resources("default", "v2")
    validate_prompt_resources("mock", "hybrid")
