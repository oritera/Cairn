from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from cairn.dispatcher.config import DispatchConfig, WorkerConfig, validate_prompt_resources
from cairn.dispatcher.workers.adapters.claudecode import ClaudeCodeDriver
from cairn.dispatcher.workers.adapters.codex import CodexDriver
from cairn.dispatcher.workers.adapters.pi import PiDriver

from conftest import make_config


def test_dispatch_config_merges_common_env_with_worker_override() -> None:
    payload = make_config().model_dump()
    payload["common_env"] = {"SHARED": "common", "OVERRIDE": "common"}
    payload["workers"][0]["env"] = {"OVERRIDE": "worker"}

    config = DispatchConfig.model_validate(payload)

    assert config.workers[0].env["SHARED"] == "common"
    assert config.workers[0].env["OVERRIDE"] == "worker"


def test_dispatch_config_defaults_worker_healthcheck_and_rejects_unknown_mode() -> None:
    payload = make_config().model_dump()
    payload["runtime"].pop("worker_healthcheck")

    assert DispatchConfig.model_validate(payload).runtime.worker_healthcheck == "startup_only"

    payload["runtime"]["worker_healthcheck"] = "sometimes"
    with pytest.raises(ValidationError):
        DispatchConfig.model_validate(payload)


def test_dispatch_config_rejects_duplicate_workers_and_excess_project_parallelism() -> None:
    payload = make_config().model_dump()
    payload["workers"].append(dict(payload["workers"][0]))
    with pytest.raises(ValidationError, match="worker names must be unique"):
        DispatchConfig.model_validate(payload)

    payload = make_config().model_dump()
    payload["runtime"]["max_project_workers"] = 3
    with pytest.raises(ValidationError, match="max_project_workers cannot exceed max_workers"):
        DispatchConfig.model_validate(payload)


def test_pi_worker_rejects_invalid_context_window() -> None:
    with pytest.raises(ValidationError, match="PI_MODEL_CONTEXT_WINDOW must be greater than 0"):
        WorkerConfig.model_validate(
            {
                "name": "pi",
                "type": "pi",
                "task_types": ["explore"],
                "max_running": 1,
                "priority": 0,
                "env": {
                    "PI_MODEL": "model",
                    "PI_BASE_URL": "http://api",
                    "PI_API_KEY": "secret",
                    "PI_PROVIDER_API": "openai-completions",
                    "PI_MODEL_CONTEXT_WINDOW": "0",
                },
            }
        )


def test_mock_worker_rejects_unknown_phase_configuration() -> None:
    with pytest.raises(ValidationError, match="unsupported mock env keys"):
        WorkerConfig.model_validate(
            {
                "name": "mock",
                "type": "mock",
                "task_types": ["explore"],
                "max_running": 1,
                "priority": 0,
                "env": {"MOCK_UNKNOWN": "{}"},
            }
        )


def test_bundled_prompt_groups_have_required_placeholders() -> None:
    validate_prompt_resources("default")
    validate_prompt_resources("mock")


def test_pi_driver_models_json_and_execute_argv_include_context_window_and_tools() -> None:
    worker = WorkerConfig.model_validate(
        {
            "name": "pi-worker",
            "type": "pi",
            "task_types": ["explore"],
            "max_running": 1,
            "priority": 0,
            "env": {
                "PI_MODEL": "model",
                "PI_BASE_URL": "http://api",
                "PI_API_KEY": "secret",
                "PI_PROVIDER_API": "openai-completions",
                "PI_MODEL_CONTEXT_WINDOW": "131072",
            },
        }
    )

    result = PiDriver().build_execute(worker, "prompt", None)
    models = json.loads(result.argv[5])

    assert models["providers"]["cairn"]["models"][0]["contextWindow"] == 131072
    assert "--tools" in result.argv
    assert result.argv[-2:] == ["-p", "prompt"]


def test_codex_driver_execute_argv_passes_model_endpoint_and_prompt() -> None:
    worker = WorkerConfig.model_validate(
        {
            "name": "codex",
            "type": "codex",
            "task_types": ["reason"],
            "max_running": 1,
            "priority": 0,
            "env": {
                "CODEX_MODEL": "gpt-test",
                "CODEX_BASE_URL": "http://api/v1",
                "OPENAI_API_KEY": "secret",
            },
        }
    )

    argv = CodexDriver().build_execute(worker, "prompt", None).argv

    assert "--model" in argv
    assert "gpt-test" in argv
    assert 'model_providers.cairn.base_url="http://api/v1"' in argv
    assert argv[-2:] == ["--", "prompt"]


def _args_worker(worker_type: str, args: list[str] | None) -> WorkerConfig:
    payload: dict = {
        "name": worker_type,
        "type": worker_type,
        "task_types": ["explore"],
        "max_running": 1,
        "priority": 0,
    }
    if args is not None:
        payload["args"] = args
    return WorkerConfig.model_validate(payload)


def test_worker_args_default_to_empty() -> None:
    assert _args_worker("claudecode", None).args == []


def test_worker_args_reject_empty_string() -> None:
    with pytest.raises(ValidationError, match=r"args\[1\] must not be empty"):
        _args_worker("claudecode", ["--verbose", ""])


def test_claudecode_driver_places_worker_args_before_prompt() -> None:
    driver = ClaudeCodeDriver()
    worker = _args_worker("claudecode", ["--verbose", "--model", "opus"])
    extra = ["--verbose", "--model", "opus"]

    execute = driver.build_execute(worker, "PROMPT", "sess-1").argv
    assert execute == ["claude", "--session-id", "sess-1", "--dangerously-skip-permissions", *extra, "-p", "--", "PROMPT"]

    conclude = driver.build_conclude(worker, "PROMPT", "sess-1")
    assert conclude == ["claude", "-r", "sess-1", "--dangerously-skip-permissions", *extra, "-p", "--", "PROMPT"]


@pytest.mark.parametrize("local", [True, False])
def test_codex_driver_places_worker_args_before_prompt(local: bool) -> None:
    driver = CodexDriver(local=local)
    worker = _args_worker("codex", ["--json"])
    if not local:
        worker.env.update({"CODEX_MODEL": "gpt-test", "CODEX_BASE_URL": "http://api/v1", "OPENAI_API_KEY": "secret"})

    execute = driver.build_execute(worker, "PROMPT", None).argv
    assert execute[-3:] == ["--json", "--", "PROMPT"]

    conclude = driver.build_conclude(worker, "PROMPT", "sess-1")
    assert conclude[-3:] == ["--json", "--", "PROMPT"]


@pytest.mark.parametrize("local", [True, False])
def test_pi_driver_places_worker_args_before_prompt(local: bool) -> None:
    driver = PiDriver(local=local)
    worker = _args_worker("pi", ["--thinking", "high"])
    if not local:
        worker.env.update(
            {
                "PI_MODEL": "model",
                "PI_BASE_URL": "http://api",
                "PI_API_KEY": "secret",
                "PI_PROVIDER_API": "openai-completions",
            }
        )

    execute = driver.build_execute(worker, "PROMPT", None).argv
    assert execute[-4:] == ["--thinking", "high", "-p", "PROMPT"]

    conclude = driver.build_conclude(worker, "PROMPT", "sess-1")
    assert conclude[-4:] == ["--thinking", "high", "-p", "PROMPT"]
