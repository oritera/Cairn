from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from cairn.dispatcher.config import DispatchConfig, ProbeTaskConfig, WorkerConfig
from cairn.dispatcher.contracts import parse_json_output, validate_probe_payload
from cairn.dispatcher.controller.planner import ProbeCommand
from cairn.dispatcher.observer.processor import process_worker_output
from cairn.dispatcher.prompting import load_prompt, probe_prompt_replacements, render_prompt
from cairn.dispatcher.protocol.client import CairnClient
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.containers import ContainerManager
from cairn.dispatcher.runtime.heartbeat import HeartbeatLease
from cairn.dispatcher.runtime.process import ProcessResult
from cairn.dispatcher.tasks.common import (
    best_effort_release,
    cancel_reason,
    did_timeout,
    observe_best_effort,
    preview,
    project_allows_conclude_fallback,
    run_worker_process,
    task_healthcheck_enabled,
    write_conclude_result_with_fact_id,
)
from cairn.dispatcher.workers.base import WorkerDriver
from cairn.dispatcher.workers.registry import get_driver

LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class _Probe:
    config: DispatchConfig
    tasks: ProbeTaskConfig
    client: CairnClient
    containers: ContainerManager
    project_id: str
    command: ProbeCommand
    intent_id: str
    worker: WorkerConfig
    cancellation: TaskCancellation
    lease: HeartbeatLease
    driver: WorkerDriver
    container_name: str = ""
    last_raw_output: str | None = None

    @property
    def label(self) -> str:
        return (
            f"project={self.project_id} intent={self.intent_id} worker={self.worker.name}"
            f" target={self.command.target.id} technique={self.command.technique}"
            f" identity={self.command.identity_id}"
        )


def run_probe_task(
    config: DispatchConfig,
    client: CairnClient,
    container_manager: ContainerManager,
    project_id: str,
    command: ProbeCommand,
    intent_id: str,
    worker: WorkerConfig,
    cancellation: TaskCancellation,
) -> str:
    """Execute one Controller command and feed the result through the Observer.

    Returns ``success`` when the probe changed the state estimate, ``stale`` when it completed
    without any innovation, or a failure outcome. The coverage cell leaves ``testing`` on every
    path: back to ``untested`` when the failure was not about the target, else to an outcome.
    """
    assert config.tasks.probe is not None
    lease = HeartbeatLease.for_intent(client, project_id, intent_id, worker.name, config.runtime.interval)
    probe = _Probe(
        config, config.tasks.probe, client, container_manager, project_id, command, intent_id,
        worker, cancellation, lease, get_driver(worker.type, config.runtime.execution),
    )
    lease.start()
    try:
        return _execute(probe)
    except Exception:
        LOG.exception("probe task crashed %s", probe.label)
        _abandon(probe, retry=True, summary="probe task crashed")
        return "failed"
    finally:
        lease.stop()


def _execute(probe: _Probe) -> str:
    probe.container_name = probe.containers.ensure_running(probe.project_id)
    if task_healthcheck_enabled(probe.config):
        health = probe.driver.check_health(probe.worker, timeout=probe.config.runtime.healthcheck_timeout)
        interrupted = _interrupted(probe, None)
        if interrupted is not None:
            return interrupted
        if not health.ok:
            LOG.warning("probe worker unhealthy %s status=%s detail=%s", probe.label, health.status, health.detail)
            _abandon(probe, retry=True, summary="worker unhealthy")
            return "unhealthy"

    state = probe.client.get_system_state(probe.project_id)
    replacements = probe_prompt_replacements(
        probe.command.target,
        probe.command.technique,
        probe.command.guidance,
        state,
        identity_id=probe.command.identity_id,
    )
    prompt = render_prompt(load_prompt(probe.config.runtime.prompt_group, "probe.md"), replacements)
    execute = probe.driver.build_execute(probe.worker, prompt, probe.driver.prepare_session())
    started = time.perf_counter()
    result = _run(probe, execute.argv, phase="probe_execute", timeout=probe.tasks.timeout)
    session = probe.driver.extract_session(execute.session, result.stdout, result.stderr)
    interrupted = _interrupted(probe, result)
    if interrupted is not None:
        return interrupted
    phase_ms = int((time.perf_counter() - started) * 1000)
    if not did_timeout(result) and result.returncode == 0:
        outcome = _accept(probe, result, source="probe_execute", phase_ms=phase_ms)
        if outcome is not None:
            return outcome
        return _conclude(probe, session, replacements)
    if did_timeout(result):
        LOG.warning("probe timed out %s execute_ms=%s", probe.label, phase_ms)
        return _conclude(probe, session, replacements)
    LOG.warning(
        "probe command failed %s code=%s stderr_preview=%s",
        probe.label,
        result.returncode,
        preview(result.stderr),
    )
    _abandon(probe, retry=False, summary=f"worker command exited {result.returncode}")
    return "failed"


def _conclude(probe: _Probe, session: str | None, replacements: dict[str, str]) -> str:
    if not probe.driver.supports_conclude() or not session:
        _abandon(probe, retry=False, summary="no parseable result and no conclude fallback")
        return "failed"
    if not project_allows_conclude_fallback(
        probe.client, probe.project_id, worker_name=probe.worker.name, intent_id=probe.intent_id
    ):
        _abandon(probe, retry=True, summary="project no longer active")
        return "failed"
    prompt = render_prompt(
        load_prompt(probe.config.runtime.prompt_group, "probe_conclude.md"), replacements
    )
    argv = probe.driver.build_conclude(probe.worker, prompt, session)
    started = time.perf_counter()
    result = _run(probe, argv, phase="probe_conclude", timeout=probe.tasks.conclude_timeout)
    interrupted = _interrupted(probe, result)
    if interrupted is not None:
        return interrupted
    phase_ms = int((time.perf_counter() - started) * 1000)
    if result.timed_out or result.returncode != 0:
        _abandon(probe, retry=False, summary="probe and conclude did not finish")
        return "failed"
    outcome = _accept(probe, result, source="probe_conclude", phase_ms=phase_ms)
    if outcome is None:
        _abandon(probe, retry=False, summary="worker output was not a valid probe result")
        return "failed"
    return outcome


def _accept(probe: _Probe, result: ProcessResult, *, source: str, phase_ms: int) -> str | None:
    """Record a parseable result; ``None`` means the output could not be used."""
    model_output: str | None = None
    try:
        model_output = probe.driver.extract_response_text(result.stdout, result.stderr)
        kind, description = validate_probe_payload(parse_json_output(model_output))
    except Exception as exc:
        raw_fallback = model_output if model_output is not None else result.stdout
        if raw_fallback and raw_fallback.strip():
            probe.last_raw_output = raw_fallback
        LOG.warning(
            "probe parse failed %s source=%s error=%s stdout_preview=%s",
            probe.label,
            source,
            exc,
            preview(result.stdout),
        )
        return None
    if kind == "rejected":
        LOG.warning("probe rejected %s source=%s", probe.label, source)
        _abandon(probe, retry=False, summary="worker rejected the probe")
        return "rejected"
    assert description is not None
    probe.last_raw_output = None
    conclude = write_conclude_result_with_fact_id(
        probe.client,
        probe.project_id,
        probe.intent_id,
        probe.worker.name,
        description,
        source=source,
        phase_ms=phase_ms,
    )
    if conclude.status != "success":
        _set_cell(probe, "untested", None)
        return "failed"
    return _observe(probe, model_output, conclude.fact_id)


def _observe(probe: _Probe, model_output: str, fact_id: str | None) -> str:
    target_id, technique, identity_id = probe.command.key
    try:
        observation = process_worker_output(
            probe.client,
            probe.project_id,
            probe.worker.name,
            model_output,
            intent_id=probe.intent_id,
            fact_id=fact_id,
            default_target_id=target_id,
            default_identity_id=identity_id,
        )
    except Exception:
        LOG.exception("observer failed for probe %s fact=%s", probe.label, fact_id)
        _set_cell(probe, "error", "observer failed to process the probe result")
        return "failed"
    target_key = (probe.command.target.entity_type, probe.command.target.name)
    answered = any(
        i.entity_id == target_id
        and i.details.get("technique") == technique
        and i.details.get("identity_id", "anonymous") == identity_id
        for i in observation.innovations
    ) or any(
        t.technique == technique
        and (t.identity_id or identity_id) == identity_id
        and (
            t.target_id == target_id
            or (t.target_id is None and t.target_key is None)
            or t.target_key == target_key
        )
        for t in observation.extracted.techniques
    )
    if not answered:
        _set_cell(probe, "error", "probe reported no result for the commanded technique")
    productive = any(
        not (i.kind == "coverage_update" and i.details.get("status") == "error")
        for i in observation.innovations
    )
    if productive:
        return "success"
    if observation.innovations:
        return "failed"
    return "stale"


def _interrupted(probe: _Probe, result: ProcessResult | None) -> str | None:
    cancelled = cancel_reason(result, probe.cancellation) if result else probe.cancellation.reason
    if cancelled is not None:
        LOG.info("probe cancelled %s reason=%s", probe.label, cancelled)
        _abandon(probe, retry=True, summary=f"cancelled: {cancelled}")
        return "cancelled"
    if probe.lease.failure is not None:
        LOG.warning("probe heartbeat lost %s status=%s", probe.label, probe.lease.failure.status_code)
        _abandon(probe, retry=True, summary="heartbeat lost")
        return "failed"
    return None


def _abandon(probe: _Probe, *, retry: bool, summary: str) -> None:
    """Retryable failures release the intent for reuse; terminal ones close it with a fact."""
    if retry:
        best_effort_release(probe.client, probe.project_id, probe.intent_id, probe.worker.name)
        _set_cell(probe, "untested", None)
        return
    description = f"{probe.command.intent_description} did not complete: {summary}"
    response = probe.client.conclude(probe.project_id, probe.intent_id, probe.worker.name, description)
    fact_id: str | None = None
    if response.ok and isinstance(response.data, dict):
        raw_fact_id = response.data.get("id")
        if isinstance(raw_fact_id, str) and raw_fact_id:
            fact_id = raw_fact_id
    elif not response.ok:
        best_effort_release(probe.client, probe.project_id, probe.intent_id, probe.worker.name)
    if probe.last_raw_output is not None:
        raw = probe.last_raw_output
        probe.last_raw_output = None
        observe_best_effort(
            probe.client,
            probe.project_id,
            probe.worker.name,
            raw,
            intent_id=probe.intent_id,
            fact_id=fact_id,
        )
    _set_cell(probe, "error", summary)


def _set_cell(probe: _Probe, status: str, summary: str | None) -> None:
    target_id, technique, identity_id = probe.command.key
    try:
        probe.client.update_coverage(
            probe.project_id,
            target_id,
            technique,
            status,
            identity_id=identity_id,
            worker_name=probe.worker.name,
            result_summary=summary,
        )
    except Exception:
        LOG.exception("probe coverage update failed %s status=%s", probe.label, status)


def _run(probe: _Probe, argv: list[str], *, phase: str, timeout: int) -> ProcessResult:
    return run_worker_process(
        probe.containers,
        probe.container_name,
        probe.worker,
        argv,
        phase=phase,
        timeout_seconds=timeout,
        lease=probe.lease,
        cancellation=probe.cancellation,
    )
