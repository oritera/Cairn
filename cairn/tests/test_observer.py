from __future__ import annotations

import json

from cairn.dispatcher.controller.techniques import applicable_techniques
from cairn.dispatcher.observer.extractor import extract_observation
from cairn.dispatcher.observer.innovator import detect_innovations
from cairn.dispatcher.observer.processor import process_worker_output
from cairn.dispatcher.tasks.common import observe_best_effort
from cairn.server.state_models import CoverageCell, Entity, EntityRelation, SystemState

NOW = "2026-01-01T00:00:00Z"


def _wrapped(**data) -> str:
    return "Here you go:\n```json\n" + json.dumps({"accepted": True, "data": data}) + "\n```"


def _state(
    entities: list[Entity] | None = None,
    coverage: list[CoverageCell] | None = None,
    relations: list[EntityRelation] | None = None,
) -> SystemState:
    return SystemState(entities=entities or [], relations=relations or [], coverage=coverage or [])


def _entity(entity_id: str, entity_type: str, name: str, **attributes) -> Entity:
    return Entity(
        id=entity_id,
        entity_type=entity_type,
        name=name,
        attributes=attributes,
        created_at=NOW,
        updated_at=NOW,
    )


def _cell(entity_id: str, technique: str, status: str) -> CoverageCell:
    return CoverageCell(target_entity_id=entity_id, technique=technique, status=status, updated_at=NOW)


# --- extractor ---


def test_extracts_structured_v2_payload() -> None:
    raw = _wrapped(
        description="ssh open",
        entities=[
            {"type": "service", "name": "10.0.0.5:22/tcp", "attributes": {"product": "OpenSSH"}},
            {"type": "host", "name": "10.0.0.5"},
        ],
        relations=[
            {
                "from": {"type": "service", "name": "10.0.0.5:22/tcp"},
                "to": {"type": "host", "name": "10.0.0.5"},
                "relation_type": "runs_on",
            }
        ],
        techniques_applied=[{"technique": "recon/port_scan", "result": "safe", "details": "1 port"}],
        follow_up_suggestions=["check ssh version", ""],
    )
    obs = extract_observation(raw)
    assert obs.structured is True
    assert obs.description == "ssh open"
    assert [e.key for e in obs.entities] == [("service", "10.0.0.5:22/tcp"), ("host", "10.0.0.5")]
    assert obs.relations[0].relation_type == "runs_on"
    assert obs.techniques[0].result == "not_vulnerable"
    assert obs.follow_ups == ["check ssh version"]
    assert obs.warnings == []


def test_malformed_items_are_skipped_with_warnings() -> None:
    raw = json.dumps(
        {
            "description": "d",
            "entities": [{"type": "toaster", "name": "x"}, "junk", {"type": "host", "name": " "}],
            "techniques_applied": [{"technique": "web/sqli", "result": "maybe"}],
            "relations": "not a list",
        }
    )
    obs = extract_observation(raw)
    assert obs.entities == [] and obs.techniques == [] and obs.relations == []
    assert len(obs.warnings) == 5


def test_legacy_description_falls_back_to_text_extraction() -> None:
    raw = json.dumps(
        {"accepted": True, "data": {"description": "Found https://app.test/login?x=1 on 10.0.0.9."}}
    )
    obs = extract_observation(raw)
    assert obs.structured is False
    keys = [e.key for e in obs.entities]
    assert keys == [("endpoint", "https://app.test/login"), ("host", "10.0.0.9")]
    assert all(e.confidence == 0.5 for e in obs.entities)


def test_free_text_without_json() -> None:
    obs = extract_observation("no json here, host 999.1.1.1 is not an ip")
    assert obs.description.startswith("no json here")
    assert obs.entities == []


# --- innovator ---


def test_known_entity_with_same_attributes_is_noise() -> None:
    state = _state([_entity("e001", "host", "10.0.0.5", os="linux")])
    obs = extract_observation(
        json.dumps({"description": "d", "entities": [{"type": "host", "name": "10.0.0.5", "attributes": {"os": "linux"}}]})
    )
    report = detect_innovations(obs, state)
    assert report.innovations == []


def test_attribute_update_carries_only_the_diff() -> None:
    state = _state([_entity("e001", "host", "10.0.0.5", os="linux")])
    obs = extract_observation(
        json.dumps(
            {
                "description": "d",
                "entities": [
                    {"type": "host", "name": "10.0.0.5", "attributes": {"os": "linux", "ports": [22]}}
                ],
            }
        )
    )
    [innovation] = detect_innovations(obs, state).innovations
    assert innovation.kind == "attribute_update"
    assert innovation.entity_id == "e001"
    assert innovation.details["attributes"] == {"ports": [22]}


def test_duplicate_entities_in_one_observation_are_merged() -> None:
    obs = extract_observation(
        json.dumps(
            {
                "description": "d",
                "entities": [
                    {"type": "host", "name": "h", "attributes": {"a": 1}, "confidence": 0.4},
                    {"type": "host", "name": "h", "attributes": {"b": 2}, "confidence": 0.9},
                ],
            }
        )
    )
    [innovation] = detect_innovations(obs, _state()).innovations
    assert innovation.details == {"attributes": {"a": 1, "b": 2}, "confidence": 0.9}


def test_low_confidence_entity_is_suppressed() -> None:
    obs = extract_observation(
        json.dumps({"description": "d", "entities": [{"type": "host", "name": "h", "confidence": 0.1}]})
    )
    report = detect_innovations(obs, _state())
    assert report.innovations == []
    assert "confidence" in report.suppressed[0]


def _technique_obs(result: str, target: object = None) -> object:
    item = {"technique": "web/sqli", "result": result}
    if target is not None:
        item["target"] = target
    return extract_observation(json.dumps({"description": "d", "techniques_applied": [item]}))


def test_negative_result_never_overrides_vulnerable() -> None:
    state = _state([_entity("e001", "endpoint", "/a")], [_cell("e001", "web/sqli", "vulnerable")])
    report = detect_innovations(_technique_obs("not_vulnerable", "e001"), state)
    assert report.innovations == []
    assert "does not override vulnerable" in report.suppressed[0]


def test_vulnerable_upgrades_not_vulnerable() -> None:
    state = _state([_entity("e001", "endpoint", "/a")], [_cell("e001", "web/sqli", "not_vulnerable")])
    [innovation] = detect_innovations(_technique_obs("vulnerable", "e001"), state).innovations
    assert innovation.kind == "new_vulnerability"


def test_error_does_not_override_conclusive_result() -> None:
    state = _state([_entity("e001", "endpoint", "/a")], [_cell("e001", "web/sqli", "not_vulnerable")])
    report = detect_innovations(_technique_obs("error", "e001"), state)
    assert report.innovations == []
    assert report.suppressed


def test_repeat_negative_is_noise() -> None:
    state = _state([_entity("e001", "endpoint", "/a")], [_cell("e001", "web/sqli", "not_vulnerable")])
    report = detect_innovations(_technique_obs("not_vulnerable", "e001"), state)
    assert report.innovations == [] and report.suppressed == []


def test_technique_without_target_uses_default_target() -> None:
    state = _state([_entity("e001", "endpoint", "/a")], [_cell("e001", "web/sqli", "testing")])
    [innovation] = detect_innovations(_technique_obs("not_vulnerable"), state, default_target_id="e001").innovations
    assert innovation.kind == "coverage_update"
    assert innovation.entity_id == "e001"


def test_technique_with_unresolvable_target_is_suppressed() -> None:
    report = detect_innovations(_technique_obs("vulnerable", "e404"), _state())
    assert report.innovations == []
    assert "unresolved target" in report.suppressed[0]


def test_relation_to_unknown_entity_is_suppressed_and_known_relation_is_noise() -> None:
    state = _state(
        [_entity("e001", "service", "s"), _entity("e002", "host", "h")],
        relations=[EntityRelation(from_entity_id="e001", to_entity_id="e002", relation_type="runs_on", created_at=NOW)],
    )
    relations = [
        {"from": {"type": "service", "name": "s"}, "to": {"type": "host", "name": "h"}, "relation_type": "runs_on"},
        {"from": {"type": "service", "name": "s"}, "to": {"type": "host", "name": "ghost"}, "relation_type": "runs_on"},
    ]
    report = detect_innovations(extract_observation(json.dumps({"description": "d", "relations": relations})), state)
    assert report.innovations == []
    assert len(report.suppressed) == 1


# --- processor against a live server ---


def test_processor_updates_state_and_seeds_coverage(live_server) -> None:
    client, pid = live_server.client, live_server.project_id
    raw = _wrapped(
        description="found ssh",
        entities=[
            {"type": "host", "name": "10.0.0.5"},
            {"type": "service", "name": "10.0.0.5:22/tcp", "attributes": {"product": "OpenSSH"}},
        ],
        relations=[
            {
                "from": {"type": "service", "name": "10.0.0.5:22/tcp"},
                "to": {"type": "host", "name": "10.0.0.5"},
                "relation_type": "runs_on",
            }
        ],
        techniques_applied=[
            {"technique": "recon/port_scan", "target": {"type": "host", "name": "10.0.0.5"}, "result": "not_vulnerable"}
        ],
    )
    result = process_worker_output(client, pid, "w1", raw, intent_id="i001", fact_id="f001")
    assert result.new_entity_ids == ["e001", "e002"]

    state = client.get_system_state(pid)
    assert {e.name for e in state.entities} == {"10.0.0.5", "10.0.0.5:22/tcp"}
    assert all(e.source_fact_id == "f001" for e in state.entities)
    assert len(state.relations) == 1
    cells = {(c.target_entity_id, c.technique): c.status for c in state.coverage}
    assert cells[("e001", "recon/port_scan")] == "not_vulnerable"
    expected = len(applicable_techniques("host")) + len(applicable_techniques("service"))
    assert len(cells) == expected

    dashboard = live_server.http.get(f"/projects/{pid}/state/dashboard").json()
    [obs] = dashboard["recent_observations"]
    assert obs["processed_at"] is not None
    assert len(obs["innovations"]) == 4

    again = process_worker_output(client, pid, "w1", raw)
    assert again.innovations == []
    assert again.new_entity_ids == []


def test_observe_best_effort_logs_and_returns_none_on_failure(live_server, caplog) -> None:
    result = observe_best_effort(
        live_server.client, "proj_404", "w1", "text", intent_id=None, fact_id=None
    )
    assert result is None
    assert "observer failed" in caplog.text


def test_structured_endpoint_url_is_normalized() -> None:
    raw = _wrapped(
        description="found search",
        entities=[{"type": "endpoint", "name": "https://app.test/search?q=1#top"}],
    )
    obs = extract_observation(raw)
    assert [e.key for e in obs.entities] == [("endpoint", "https://app.test/search")]


def test_discovering_credential_seeds_authenticated_endpoint_cells(live_server) -> None:
    client, pid = live_server.client, live_server.project_id
    # First discover an endpoint and mark anonymous authz_bypass as not_vulnerable (e.g. 403)
    ep_raw = _wrapped(
        description="found admin",
        entities=[{"type": "endpoint", "name": "https://app.test/admin"}],
        techniques_applied=[
            {
                "target": {"type": "endpoint", "name": "https://app.test/admin"},
                "technique": "web/authz_bypass",
                "identity_id": "anonymous",
                "result": "not_vulnerable",
                "details": "403 for anonymous",
            }
        ],
    )
    process_worker_output(client, pid, "w1", ep_raw)

    # Later discover a credential; Observer must seed authenticated cells on existing endpoints
    cred_raw = _wrapped(
        description="found user token",
        entities=[{"type": "credential", "name": "alice@app.test", "attributes": {"role": "user"}}],
    )
    process_worker_output(client, pid, "w1", cred_raw)

    state = client.get_system_state(pid)
    cred = next(e for e in state.entities if e.entity_type == "credential")
    ep = next(e for e in state.entities if e.entity_type == "endpoint")
    cells = {(c.target_entity_id, c.technique, c.identity_id): c.status for c in state.coverage}
    assert cells[(ep.id, "web/authz_bypass", "anonymous")] == "not_vulnerable"
    assert cells[(ep.id, "web/authz_bypass", cred.id)] == "untested"


def test_confirmed_vulnerability_seeds_chaining_follow_up(live_server) -> None:
    client, pid = live_server.client, live_server.project_id
    raw = _wrapped(
        description="sqli confirmed",
        entities=[{"type": "endpoint", "name": "https://app.test/items"}],
        techniques_applied=[
            {
                "target": {"type": "endpoint", "name": "https://app.test/items"},
                "technique": "web/sqli",
                "result": "vulnerable",
                "details": "id param injectable",
            }
        ],
    )
    process_worker_output(client, pid, "w1", raw)
    state = client.get_system_state(pid)
    ep = next(e for e in state.entities if e.entity_type == "endpoint")
    cells = {(c.target_entity_id, c.technique, c.identity_id): c.status for c in state.coverage}
    assert cells[(ep.id, "web/sqli", "anonymous")] == "vulnerable"
    assert cells[(ep.id, "exploit/verify_and_extract", "anonymous")] == "untested"
