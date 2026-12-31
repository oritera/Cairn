from __future__ import annotations

import json
import subprocess
import sys

from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.workers.adapters.tool import ToolDriver, _RUNNER, format_tool_fact
from cairn.dispatcher.workers.registry import get_driver


def test_registry_exposes_tool_driver():
    assert get_driver("tool").type_name == "tool"
    assert get_driver("tool", "local").type_name == "tool"


def test_tool_worker_config_validates():
    w = WorkerConfig(
        name="fuzzer",
        type="tool",
        task_types=["explore"],
        max_running=1,
        priority=0,
        env={"CAIRN_TOOL_CMD": "echo hi"},
    )
    assert w.type == "tool"


def test_format_evidence_tagged_fact():
    payload = format_tool_fact("nuclei -u http://t", 0, "found: cve-2026-1\n", "")
    assert payload["accepted"] is True
    desc = payload["data"]["description"]
    assert desc.startswith("[EVIDENCE: command]")
    assert "cve-2026-1" in desc
    assert set(payload["data"]) == {"description"}  # matches explore contract


def test_format_nonzero_no_output_rejected():
    payload = format_tool_fact("false", 1, "", "")
    assert payload["accepted"] is False


def test_format_truncates():
    big = "A" * 10000
    payload = format_tool_fact("gen", 0, big, "", limit=100)
    assert "truncated" in payload["data"]["description"]


def test_health_requires_cmd():
    d = ToolDriver()
    bad = WorkerConfig(name="t", type="tool", task_types=["explore"], max_running=1, priority=0, env={})
    assert d.check_health(bad, timeout=5).ok is False
    good = WorkerConfig(
        name="t", type="tool", task_types=["explore"], max_running=1, priority=0,
        env={"CAIRN_TOOL_CMD": "echo hi"},
    )
    assert d.check_health(good, timeout=5).ok is True


def test_runner_executes_command_and_emits_evidence(tmp_path):
    # Run the real in-container runner locally; python3 is available.
    proc = subprocess.run(
        [sys.executable, "-c", _RUNNER, "i003"],
        env={"CAIRN_TOOL_CMD": "echo scan-intent-$0", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["accepted"] is True
    assert "[EVIDENCE: command]" in payload["data"]["description"]


def test_runner_missing_cmd_is_rejected():
    proc = subprocess.run(
        [sys.executable, "-c", _RUNNER, ""],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["accepted"] is False
    assert "CAIRN_TOOL_CMD" in payload["reason"]
