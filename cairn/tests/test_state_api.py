from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from cairn.server import db
from cairn.server.app import app


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "cairn.db")
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def project_id(client: TestClient) -> str:
    response = client.post(
        "/projects", json={"title": "t", "origin": "10.0.0.1", "goal": "find vulns"}
    )
    assert response.status_code == 201
    return response.json()["project"]["id"]


def _entity(client: TestClient, project_id: str, **body) -> dict:
    response = client.post(f"/projects/{project_id}/state/entities", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_upsert_entity_creates_then_merges_attributes(client: TestClient, project_id: str) -> None:
    first = _entity(client, project_id, entity_type="host", name="10.0.0.1", attributes={"os": "linux"})
    assert first["created"] is True
    assert first["entity"]["id"] == "e001"

    second = _entity(
        client, project_id, entity_type="host", name="10.0.0.1", attributes={"ports": [22]}
    )
    assert second["created"] is False
    assert second["entity"]["id"] == "e001"
    assert second["entity"]["attributes"] == {"os": "linux", "ports": [22]}


def test_same_name_different_type_is_distinct_entity(client: TestClient, project_id: str) -> None:
    host = _entity(client, project_id, entity_type="host", name="example.com")
    domain = _entity(client, project_id, entity_type="domain", name="example.com")
    assert host["entity"]["id"] != domain["entity"]["id"]


def test_entity_rejects_unknown_type(client: TestClient, project_id: str) -> None:
    response = client.post(
        f"/projects/{project_id}/state/entities", json={"entity_type": "toaster", "name": "x"}
    )
    assert response.status_code == 422


def test_state_on_missing_project_is_404(client: TestClient) -> None:
    assert client.get("/projects/proj_999/state").status_code == 404


def test_coverage_seed_does_not_overwrite_tested_cells(client: TestClient, project_id: str) -> None:
    eid = _entity(client, project_id, entity_type="endpoint", name="/login")["entity"]["id"]
    seed = {"cells": [{"target_entity_id": eid, "technique": "web/sqli", "priority": 0.8}]}
    response = client.post(f"/projects/{project_id}/state/coverage/seed", json=seed)
    assert response.status_code == 200
    assert response.json()[0]["status"] == "untested"

    response = client.put(
        f"/projects/{project_id}/state/coverage/{eid}/web/sqli",
        json={"status": "not_vulnerable", "result_summary": "parameterized"},
    )
    assert response.status_code == 200
    assert response.json()["technique"] == "web/sqli"
    assert response.json()["priority"] == 0.8

    response = client.post(f"/projects/{project_id}/state/coverage/seed", json=seed)
    assert response.json()[0]["status"] == "not_vulnerable"


def test_coverage_for_unknown_entity_is_404(client: TestClient, project_id: str) -> None:
    response = client.put(
        f"/projects/{project_id}/state/coverage/e999/web/sqli", json={"status": "testing"}
    )
    assert response.status_code == 404


def test_coverage_summary_and_gaps_ordered_by_priority(client: TestClient, project_id: str) -> None:
    eid = _entity(client, project_id, entity_type="host", name="h")["entity"]["id"]
    cells = [
        {"target_entity_id": eid, "technique": "low", "priority": 0.1},
        {"target_entity_id": eid, "technique": "high", "priority": 0.9},
        {"target_entity_id": eid, "technique": "done", "priority": 1.0},
    ]
    client.post(f"/projects/{project_id}/state/coverage/seed", json={"cells": cells})
    client.put(f"/projects/{project_id}/state/coverage/{eid}/done", json={"status": "vulnerable"})

    summary = client.get(f"/projects/{project_id}/state/coverage").json()
    assert summary["total"] == 3
    assert summary["untested"] == 2
    assert summary["vulnerable"] == 1

    gaps = client.get(f"/projects/{project_id}/state/coverage/gaps", params={"limit": 5}).json()
    assert [gap["technique"] for gap in gaps] == ["high", "low"]


def test_empty_coverage_summary(client: TestClient, project_id: str) -> None:
    summary = client.get(f"/projects/{project_id}/state/coverage").json()
    assert summary["total"] == 0


def test_relation_requires_existing_entities(client: TestClient, project_id: str) -> None:
    host = _entity(client, project_id, entity_type="host", name="h")["entity"]["id"]
    svc = _entity(client, project_id, entity_type="service", name="h:22/ssh")["entity"]["id"]
    body = {"from_entity_id": svc, "to_entity_id": host, "relation_type": "runs_on"}
    response = client.post(f"/projects/{project_id}/state/relations", json=body)
    assert response.status_code == 201
    response = client.post(f"/projects/{project_id}/state/relations", json=body)
    assert response.status_code == 201

    state = client.get(f"/projects/{project_id}/state").json()
    assert len(state["relations"]) == 1

    bad = {"from_entity_id": svc, "to_entity_id": "e999", "relation_type": "runs_on"}
    assert client.post(f"/projects/{project_id}/state/relations", json=bad).status_code == 404


def test_observation_lifecycle_and_dashboard(client: TestClient, project_id: str) -> None:
    response = client.post(
        f"/projects/{project_id}/state/observations",
        json={"worker_name": "w1", "intent_id": "i001", "raw_text": "port 22 open"},
    )
    assert response.status_code == 201
    obs = response.json()
    assert obs["id"] == "o001"
    assert obs["processed_at"] is None

    response = client.post(
        f"/projects/{project_id}/state/observations/o001/processed",
        json={"structured": {"entities": []}, "innovations": [{"kind": "new_entity"}]},
    )
    assert response.status_code == 200
    assert response.json()["innovations"] == [{"kind": "new_entity"}]
    assert response.json()["processed_at"] is not None

    dashboard = client.get(f"/projects/{project_id}/state/dashboard").json()
    assert [o["id"] for o in dashboard["recent_observations"]] == ["o001"]
    assert dashboard["summary"]["total"] == 0


def test_processing_unknown_observation_is_404(client: TestClient, project_id: str) -> None:
    response = client.post(
        f"/projects/{project_id}/state/observations/o404/processed",
        json={"structured": {}, "innovations": []},
    )
    assert response.status_code == 404


def test_deleting_project_removes_state(client: TestClient, project_id: str) -> None:
    _entity(client, project_id, entity_type="host", name="h")
    assert client.delete(f"/projects/{project_id}").status_code in (200, 204)
    with db.get_conn() as conn:
        rows = conn.execute("SELECT COUNT(*) FROM entities WHERE project_id = ?", (project_id,))
        assert rows.fetchone()[0] == 0


def test_upsert_entity_preserves_higher_confidence(client: TestClient, project_id: str) -> None:
    first = _entity(client, project_id, entity_type="host", name="10.0.0.1", confidence=0.95)
    assert first["entity"]["confidence"] == 0.95
    second = _entity(client, project_id, entity_type="host", name="10.0.0.1", confidence=0.5)
    assert second["entity"]["confidence"] == 0.95


def test_coverage_update_enforces_monotonicity_server_side(client: TestClient, project_id: str) -> None:
    eid = _entity(client, project_id, entity_type="endpoint", name="https://app.test/a")["entity"]["id"]
    client.put(f"/projects/{project_id}/state/coverage/{eid}/web/sqli", json={"status": "not_vulnerable"})
    # Error cannot overwrite conclusive not_vulnerable
    res = client.put(
        f"/projects/{project_id}/state/coverage/{eid}/web/sqli",
        json={"status": "error", "result_summary": "timed out"},
    )
    assert res.json()["status"] == "not_vulnerable"
    # Vulnerable upgrades not_vulnerable
    res = client.put(
        f"/projects/{project_id}/state/coverage/{eid}/web/sqli",
        json={"status": "vulnerable", "result_summary": "confirmed"},
    )
    assert res.json()["status"] == "vulnerable"
    # Neither not_vulnerable nor error can downgrade vulnerable
    for bad in ("not_vulnerable", "error", "untested"):
        res = client.put(f"/projects/{project_id}/state/coverage/{eid}/web/sqli", json={"status": bad})
        assert res.json()["status"] == "vulnerable"


def test_coverage_cells_are_scoped_by_identity(client: TestClient, project_id: str) -> None:
    eid = _entity(client, project_id, entity_type="endpoint", name="https://app.test/admin")["entity"]["id"]
    client.post(
        f"/projects/{project_id}/state/coverage/seed",
        json={
            "cells": [
                {"target_entity_id": eid, "technique": "web/authz_bypass", "identity_id": "anonymous"},
                {"target_entity_id": eid, "technique": "web/authz_bypass", "identity_id": "e002"},
            ]
        },
    )
    client.put(
        f"/projects/{project_id}/state/coverage/{eid}/web/authz_bypass",
        json={"status": "not_vulnerable", "identity_id": "anonymous", "result_summary": "403"},
    )
    state = client.get(f"/projects/{project_id}/state").json()
    by_id = {c["identity_id"]: c["status"] for c in state["coverage"]}
    assert by_id == {"anonymous": "not_vulnerable", "e002": "untested"}
