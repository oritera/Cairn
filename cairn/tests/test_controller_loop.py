from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from cairn.dispatcher.config import MOCK_ALLOWED_OUTCOMES
from cairn.dispatcher.scheduler.loop import PROBE_INTENT_CREATOR, DispatcherLoop
from cairn.server.state_models import SystemState


def _phase(phase: str, outcome: str) -> str:
    outcomes = dict.fromkeys(MOCK_ALLOWED_OUTCOMES[phase], 0)
    outcomes[outcome] = 1
    return json.dumps({"delay": [0, 0], "outcomes": outcomes})


def _probe(outcome: str) -> str:
    return _phase("probe", outcome)


def _loop(tmp_path: Path, live_server, monkeypatch, *, mode: str, probe: str, **runtime: Any) -> DispatcherLoop:
    config = {
        "server": "http://testserver",
        "runtime": {
            "interval": 1,
            "max_workers": 2,
            "max_running_projects": 1,
            "max_project_workers": 2,
            "healthcheck_timeout": 2,
            "prompt_group": "mock",
            "execution": "local",
            "dispatch_mode": mode,
            **runtime,
        },
        "tasks": {
            "bootstrap": {"timeout": 5, "conclude_timeout": 5},
            "reason": {"timeout": 5},
            "explore": {"timeout": 5, "conclude_timeout": 5},
            "probe": {"timeout": 5, "conclude_timeout": 5},
        },
        "local": {"workspace_root": str(tmp_path / "work")},
        "workers": [
            {
                "name": "mock-worker",
                "type": "mock",
                "task_types": ["bootstrap", "reason", "explore", "probe"],
                "max_running": 2,
                "priority": 0,
                "env": {
                    "MOCK_PROBE": probe,
                    "MOCK_BOOTSTRAP": _phase("bootstrap", "fact"),
                    "MOCK_BOOTSTRAP_CONCLUDE": _phase("bootstrap_conclude", "fact"),
                },
            }
        ],
    }
    path = tmp_path / "dispatch.yaml"
    path.write_text(yaml.safe_dump(config))
    loop = DispatcherLoop(path)
    loop.client.close()
    monkeypatch.setattr(loop, "client", live_server.client)
    return loop


def _tick(loop: DispatcherLoop) -> int:
    """One dispatcher iteration; waits for whatever it dispatched. Returns tasks dispatched."""
    loop._reap_futures()
    summaries = loop.client.list_projects()
    loop._initialize_reason_checkpoints(summaries)
    loop._refresh_runtime_projects(summaries)
    loop._cancel_inactive_tasks(summaries)
    loop._dispatch_available(summaries)
    dispatched = len(loop.futures)
    for future in list(loop.futures):
        future.result(timeout=10)
    loop._reap_futures()
    return dispatched


def _run_until_idle(loop: DispatcherLoop, max_ticks: int = 20) -> None:
    for _ in range(max_ticks):
        if _tick(loop) == 0:
            return
    raise AssertionError("controller did not settle")


def _origin(live_server, origin: str) -> str:
    """Replace the fixture's default project so the loop sees only this one."""
    live_server.http.delete(f"/projects/{live_server.project_id}")
    response = live_server.http.post("/projects", json={"title": "t", "origin": origin, "goal": "assess"})
    response.raise_for_status()
    return response.json()["project"]["id"]


def _state(live_server, project_id: str) -> SystemState:
    return live_server.client.get_system_state(project_id)


@pytest.fixture
def close_loops():
    loops: list[DispatcherLoop] = []
    yield loops
    for loop in loops:
        loop.executor.shutdown(wait=True)
        loop.cleanup_executor.shutdown(wait=True)


def test_v2_seeds_from_origin_probes_and_completes(tmp_path, live_server, monkeypatch, close_loops) -> None:
    loop = _loop(tmp_path, live_server, monkeypatch, mode="v2", probe=_probe("not_vulnerable"))
    close_loops.append(loop)
    project_id = _origin(live_server, "Assess 10.0.0.9")

    _run_until_idle(loop)

    detail = live_server.client.get_project(project_id)
    assert detail.project.status == "completed"
    state = _state(live_server, project_id)
    assert [(e.entity_type, e.name) for e in state.entities] == [("host", "10.0.0.9")]
    assert [(c.technique, c.status) for c in state.coverage] == [("recon/port_scan", "not_vulnerable")]
    probe_intents = [i for i in detail.intents if i.creator == PROBE_INTENT_CREATOR and i.to != "goal"]
    assert [i.description for i in probe_intents] == ["[probe recon/port_scan] host 10.0.0.9"]
    assert probe_intents[0].to is not None
    completion = next(i for i in detail.intents if i.to == "goal")
    assert "Coverage converged" in completion.description


def test_v2_discovery_grows_coverage_map_within_policy(tmp_path, live_server, monkeypatch, close_loops) -> None:
    loop = _loop(tmp_path, live_server, monkeypatch, mode="v2", probe=_probe("discover"))
    close_loops.append(loop)
    project_id = _origin(live_server, "10.0.0.7")
    live_server.http.put(
        f"/projects/{project_id}/state/policy", json={"allowed_categories": ["recon"]}
    ).raise_for_status()

    _run_until_idle(loop)

    state = _state(live_server, project_id)
    types = sorted(e.entity_type for e in state.entities)
    assert types == ["endpoint", "host", "service"]
    tested = {c.technique for c in state.coverage if c.status == "not_vulnerable"}
    assert tested == {"recon/port_scan", "recon/service_version"}
    assert all(c.status == "untested" for c in state.coverage if not c.technique.startswith("recon/"))
    assert len(state.relations) == 2
    assert live_server.client.get_project(project_id).project.status == "completed"


def test_v2_vulnerability_is_reported_in_completion(tmp_path, live_server, monkeypatch, close_loops) -> None:
    loop = _loop(tmp_path, live_server, monkeypatch, mode="v2", probe=_probe("vulnerable"))
    close_loops.append(loop)
    project_id = _origin(live_server, "10.0.0.8")

    _run_until_idle(loop)

    completion = next(i for i in live_server.client.get_project(project_id).intents if i.to == "goal")
    assert "1 vulnerable" in completion.description
    assert "recon/port_scan on host 10.0.0.8" in completion.description
    assert completion.from_ != ["origin"]


def test_v2_waits_for_human_entities_when_origin_names_none(tmp_path, live_server, monkeypatch, close_loops) -> None:
    loop = _loop(tmp_path, live_server, monkeypatch, mode="v2", probe=_probe("not_vulnerable"))
    close_loops.append(loop)
    project_id = _origin(live_server, "the staging app")

    assert _tick(loop) == 0
    assert live_server.client.get_project(project_id).project.status == "active"

    live_server.client.upsert_entity(project_id, "host", "10.1.1.1", {})
    live_server.client.seed_coverage(project_id, [{"target_entity_id": "e001", "technique": "recon/port_scan"}])
    _run_until_idle(loop)
    assert live_server.client.get_project(project_id).project.status == "completed"


def test_failed_probes_mark_cells_error_and_stall_until_state_changes(
    tmp_path, live_server, monkeypatch, close_loops
) -> None:
    loop = _loop(
        tmp_path,
        live_server,
        monkeypatch,
        mode="v2",
        probe=_probe("invalid_json"),
        controller={"stagnation_rounds": 2},
        max_project_workers=1,
    )
    close_loops.append(loop)
    project_id = _origin(live_server, "10.0.0.1 10.0.0.2 10.0.0.3 10.0.0.4")

    _run_until_idle(loop)

    state = _state(live_server, project_id)
    statuses = sorted(c.status for c in state.coverage)
    assert statuses == ["error", "error", "untested", "untested"]
    assert live_server.client.get_project(project_id).project.status == "active"
    detail = live_server.client.get_project(project_id)
    failure_facts = [f for f in detail.facts if "did not complete" in f.description]
    assert len(failure_facts) == 2
    assert all(i.to is not None for i in detail.intents if i.creator == PROBE_INTENT_CREATOR)

    live_server.http.post(f"/projects/{project_id}/hints", json={"content": "look at 10.0.0.4", "creator": "human"})
    assert _tick(loop) == 1


def test_hybrid_falls_back_to_bootstrap_when_controller_has_nothing(
    tmp_path, live_server, monkeypatch, close_loops
) -> None:
    loop = _loop(tmp_path, live_server, monkeypatch, mode="hybrid", probe=_probe("not_vulnerable"))
    close_loops.append(loop)
    project_id = _origin(live_server, "start")

    assert _tick(loop) == 1

    detail = live_server.client.get_project(project_id)
    assert [i.creator for i in detail.intents] == ["dispatcher.bootstrap"]
    assert detail.intents[0].to is not None
    dashboard = live_server.http.get(f"/projects/{project_id}/state/dashboard").json()
    assert [o["intent_id"] for o in dashboard["recent_observations"]] == [detail.intents[0].id]


def test_released_probe_intent_is_reused(tmp_path, live_server, monkeypatch, close_loops) -> None:
    loop = _loop(tmp_path, live_server, monkeypatch, mode="v2", probe=_probe("not_vulnerable"))
    close_loops.append(loop)
    project_id = _origin(live_server, "10.0.0.6")
    live_server.http.post(
        f"/projects/{project_id}/intents",
        json={
            "from": ["origin"],
            "description": "[probe recon/port_scan] host 10.0.0.6",
            "creator": PROBE_INTENT_CREATOR,
            "worker": None,
        },
    ).raise_for_status()

    _run_until_idle(loop)

    intents = live_server.client.get_project(project_id).intents
    probes = [i for i in intents if i.creator == PROBE_INTENT_CREATOR and i.to != "goal"]
    assert [(i.id, i.to is not None) for i in probes] == [("i001", True)]


def test_orphaned_testing_cells_are_reset_once(tmp_path, live_server, monkeypatch, close_loops) -> None:
    loop = _loop(tmp_path, live_server, monkeypatch, mode="v2", probe=_probe("not_vulnerable"))
    close_loops.append(loop)
    project_id = _origin(live_server, "10.0.0.3")
    live_server.client.upsert_entity(project_id, "host", "10.0.0.3", {})
    live_server.client.seed_coverage(project_id, [{"target_entity_id": "e001", "technique": "recon/port_scan"}])
    live_server.client.update_coverage(project_id, "e001", "recon/port_scan", "testing")

    _run_until_idle(loop)

    assert [c.status for c in _state(live_server, project_id).coverage] == ["not_vulnerable"]


def test_errored_probes_do_not_converge_and_preserve_raw_observation(
    tmp_path, live_server, monkeypatch, close_loops
) -> None:
    loop = _loop(
        tmp_path,
        live_server,
        monkeypatch,
        mode="v2",
        probe=_probe("invalid_json"),
        controller={"stagnation_rounds": 5},
        max_project_workers=1,
    )
    close_loops.append(loop)
    project_id = _origin(live_server, "10.0.0.42")

    _run_until_idle(loop)

    # Single cell errored -> must NOT mark project completed as converged
    assert live_server.client.get_project(project_id).project.status == "active"
    state = _state(live_server, project_id)
    assert [c.status for c in state.coverage] == ["error"]
    # Raw output was still captured by Observer fallback
    dashboard = live_server.client.get_dashboard(project_id)
    assert len(dashboard.recent_observations) == 1
    assert dashboard.recent_observations[0].processed_at is not None


def test_follow_up_suggestions_boost_next_probe_priority(
    tmp_path, live_server, monkeypatch, close_loops
) -> None:
    loop = _loop(
        tmp_path,
        live_server,
        monkeypatch,
        mode="v2",
        probe=_probe("not_vulnerable"),
        max_project_workers=1,
    )
    close_loops.append(loop)
    project_id = _origin(live_server, "10.0.0.1 10.0.0.2")
    # Seed both hosts with equal priority, then record an observation whose follow-up names 10.0.0.2
    live_server.client.upsert_entity(project_id, "host", "10.0.0.1", {})
    live_server.client.upsert_entity(project_id, "host", "10.0.0.2", {})
    live_server.client.seed_coverage(
        project_id,
        [
            {"target_entity_id": "e001", "technique": "recon/port_scan", "priority": 0.5},
            {"target_entity_id": "e002", "technique": "recon/port_scan", "priority": 0.5},
        ],
    )
    obs = live_server.client.store_observation(project_id, "w0", None, "raw")
    live_server.client.mark_observation_processed(
        project_id, obs.id, {"follow_ups": ["Check 10.0.0.2 immediately"]}, []
    )

    assert _tick(loop) == 1
    state = _state(live_server, project_id)
    by_target = {c.target_entity_id: c.status for c in state.coverage}
    assert by_target == {"e001": "untested", "e002": "not_vulnerable"}


def test_resetting_errored_cell_resumes_stalled_controller(
    tmp_path, live_server, monkeypatch, close_loops
) -> None:
    loop = _loop(
        tmp_path,
        live_server,
        monkeypatch,
        mode="v2",
        probe=_probe("invalid_json"),
        controller={"stagnation_rounds": 1},
        max_project_workers=1,
    )
    close_loops.append(loop)
    project_id = _origin(live_server, "10.0.0.1 10.0.0.2")

    # First probe errors -> hits stagnation_rounds=1 and stalls
    assert _tick(loop) == 1
    assert _tick(loop) == 0

    # Operator resets the errored cell back to untested -> controller must resume
    live_server.client.update_coverage(project_id, "e001", "recon/port_scan", "untested")
    assert _tick(loop) == 1


def test_urgent_exploit_follow_up_runs_even_above_threshold(
    tmp_path, live_server, monkeypatch, close_loops
) -> None:
    loop = _loop(
        tmp_path,
        live_server,
        monkeypatch,
        mode="v2",
        probe=_probe("not_vulnerable"),
        controller={"coverage_threshold": 0.5},
        max_project_workers=1,
    )
    close_loops.append(loop)
    project_id = _origin(live_server, "start")
    ep = live_server.client.upsert_entity(project_id, "endpoint", "https://app.test/items", {})[0]
    live_server.client.seed_coverage(
        project_id,
        [
            {"target_entity_id": ep.id, "technique": "web/sqli", "priority": 0.6},
            {"target_entity_id": ep.id, "technique": "web/xss", "priority": 0.4},
            {"target_entity_id": ep.id, "technique": "exploit/verify_and_extract", "priority": 0.95},
        ],
    )
    # 2 of 3 cells already concluded (67% >= 50% threshold), but urgent exploit follow-up is untested
    live_server.client.update_coverage(project_id, ep.id, "web/sqli", "vulnerable")
    live_server.client.update_coverage(project_id, ep.id, "web/xss", "not_vulnerable")

    assert _tick(loop) == 1
    state = _state(live_server, project_id)
    by_tech = {c.technique: c.status for c in state.coverage}
    assert by_tech["exploit/verify_and_extract"] == "not_vulnerable"
