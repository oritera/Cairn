from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import logging
import threading

from pydantic import TypeAdapter
import requests
from requests.adapters import HTTPAdapter

from cairn.server.models import Intent, ProjectDetail, ProjectSummary, Settings
from cairn.server.state_models import (
    CoverageCell,
    CoverageSummary,
    Dashboard,
    Entity,
    Observation,
    ProjectPolicy,
    SystemState,
)

LOG = logging.getLogger(__name__)


class ProtocolError(RuntimeError):
    def __init__(self, message: str, status_code: int, response_text: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.response_text = response_text


@dataclass(slots=True)
class ApiResult:
    status_code: int
    data: Any | None = None
    text: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300


class CairnClient:
    def __init__(self, base_url: str, timeout: float = 10.0):
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._summary_adapter = TypeAdapter(list[ProjectSummary])
        self._coverage_adapter = TypeAdapter(list[CoverageCell])
        self._local = threading.local()
        self._sessions: dict[int, requests.Session] = {}
        self._sessions_lock = threading.Lock()

    def close(self) -> None:
        with self._sessions_lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close()

    def list_projects(self) -> list[ProjectSummary]:
        response = self._session().get(self._url("/projects"), timeout=self._timeout)
        response.raise_for_status()
        return self._summary_adapter.validate_python(response.json())

    def get_project(self, project_id: str) -> ProjectDetail:
        response = self._session().get(self._url(f"/projects/{project_id}"), timeout=self._timeout)
        response.raise_for_status()
        return ProjectDetail.model_validate(response.json())

    def get_settings(self) -> Settings:
        response = self._session().get(self._url("/settings"), timeout=self._timeout)
        response.raise_for_status()
        return Settings.model_validate(response.json())

    def export_project(self, project_id: str) -> str:
        response = self._session().get(
            self._url(f"/projects/{project_id}/export"),
            params={"format": "yaml"},
            timeout=self._timeout,
        )
        response.raise_for_status()
        return response.text

    def heartbeat(self, project_id: str, intent_id: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/intents/{intent_id}/heartbeat",
            json={"worker": worker},
        )

    def claim_reason(self, project_id: str, worker: str, trigger: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/reason/claim",
            json={"worker": worker, "trigger": trigger},
        )

    def reason_heartbeat(self, project_id: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/reason/heartbeat",
            json={"worker": worker},
        )

    def release_reason(self, project_id: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/reason/release",
            json={"worker": worker},
        )

    def release(self, project_id: str, intent_id: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/intents/{intent_id}/release",
            json={"worker": worker},
        )

    def conclude(self, project_id: str, intent_id: str, worker: str, description: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/intents/{intent_id}/conclude",
            json={"worker": worker, "description": description},
        )

    def complete(self, project_id: str, from_ids: list[str], description: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/complete",
            json={"from": from_ids, "description": description, "worker": worker},
        )

    def create_intent(self, project_id: str, from_ids: list[str], description: str, creator: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/intents",
            json={"from": from_ids, "description": description, "creator": creator, "worker": None},
        )

    def get_system_state(self, project_id: str) -> SystemState:
        response = self._session().get(
            self._url(f"/projects/{project_id}/state"), timeout=self._timeout
        )
        response.raise_for_status()
        return SystemState.model_validate(response.json())

    def get_coverage_summary(self, project_id: str) -> CoverageSummary:
        response = self._session().get(
            self._url(f"/projects/{project_id}/state/coverage"), timeout=self._timeout
        )
        response.raise_for_status()
        return CoverageSummary.model_validate(response.json())

    def get_coverage_gaps(self, project_id: str, limit: int) -> list[CoverageCell]:
        response = self._session().get(
            self._url(f"/projects/{project_id}/state/coverage/gaps"),
            params={"limit": limit},
            timeout=self._timeout,
        )
        response.raise_for_status()
        return self._coverage_adapter.validate_python(response.json())

    def get_dashboard(self, project_id: str, observations: int = 20) -> Dashboard:
        response = self._session().get(
            self._url(f"/projects/{project_id}/state/dashboard"),
            params={"observations": observations},
            timeout=self._timeout,
        )
        response.raise_for_status()
        return Dashboard.model_validate(response.json())

    def get_policy(self, project_id: str) -> ProjectPolicy:
        response = self._session().get(
            self._url(f"/projects/{project_id}/state/policy"), timeout=self._timeout
        )
        response.raise_for_status()
        return ProjectPolicy.model_validate(response.json())

    def upsert_entity(
        self,
        project_id: str,
        entity_type: str,
        name: str,
        attributes: dict[str, Any],
        *,
        confidence: float = 1.0,
        source_fact_id: str | None = None,
    ) -> tuple[Entity, bool]:
        data = self._state_write(
            "POST",
            f"/projects/{project_id}/state/entities",
            {
                "entity_type": entity_type,
                "name": name,
                "attributes": attributes,
                "confidence": confidence,
                "source_fact_id": source_fact_id,
            },
        )
        return Entity.model_validate(data["entity"]), bool(data["created"])

    def create_relation(
        self, project_id: str, from_entity_id: str, to_entity_id: str, relation_type: str
    ) -> None:
        self._state_write(
            "POST",
            f"/projects/{project_id}/state/relations",
            {
                "from_entity_id": from_entity_id,
                "to_entity_id": to_entity_id,
                "relation_type": relation_type,
            },
        )

    def seed_coverage(self, project_id: str, cells: list[dict[str, Any]]) -> None:
        self._state_write("POST", f"/projects/{project_id}/state/coverage/seed", {"cells": cells})

    def update_coverage(
        self,
        project_id: str,
        target_entity_id: str,
        technique: str,
        status: str,
        *,
        identity_id: str = "anonymous",
        worker_name: str | None = None,
        result_summary: str | None = None,
        source_fact_id: str | None = None,
    ) -> CoverageCell:
        data = self._state_write(
            "PUT",
            f"/projects/{project_id}/state/coverage/{target_entity_id}/{technique}",
            {
                "status": status,
                "identity_id": identity_id,
                "worker_name": worker_name,
                "result_summary": result_summary,
                "source_fact_id": source_fact_id,
            },
        )
        return CoverageCell.model_validate(data)

    def store_observation(
        self, project_id: str, worker_name: str, intent_id: str | None, raw_text: str
    ) -> Observation:
        data = self._state_write(
            "POST",
            f"/projects/{project_id}/state/observations",
            {"worker_name": worker_name, "intent_id": intent_id, "raw_text": raw_text},
        )
        return Observation.model_validate(data)

    def mark_observation_processed(
        self,
        project_id: str,
        observation_id: str,
        structured: dict[str, Any],
        innovations: list[dict[str, Any]],
    ) -> None:
        self._state_write(
            "POST",
            f"/projects/{project_id}/state/observations/{observation_id}/processed",
            {"structured": structured, "innovations": innovations},
        )

    def _state_write(self, method: str, path: str, body: dict[str, Any]) -> Any:
        result = self._request_json(method, path, json=body)
        if not result.ok:
            raise ProtocolError(
                f"{method} {path} failed with status {result.status_code}",
                result.status_code,
                result.text,
            )
        return result.data

    def _request_json(self, method: str, path: str, json: dict[str, Any]) -> ApiResult:
        try:
            response = self._session().request(
                method,
                self._url(path),
                json=json,
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            LOG.warning("request failed method=%s path=%s error=%s", method, path, exc)
            return ApiResult(status_code=0, text=str(exc))
        data: Any | None = None
        if response.headers.get("content-type", "").startswith("application/json"):
            data = response.json()
        return ApiResult(status_code=response.status_code, data=data, text=response.text)

    def _url(self, path: str) -> str:
        return f"{self._base_url}{path}"

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is not None:
            return session

        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=64, pool_maxsize=64, pool_block=False)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        self._local.session = session
        with self._sessions_lock:
            self._sessions[threading.get_ident()] = session
        return session
