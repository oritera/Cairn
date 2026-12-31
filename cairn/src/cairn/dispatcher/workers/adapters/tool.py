"""Tool-grounded worker driver.

LLM drivers (claudecode/codex/pi) reason and emit a fact. 2026 results
(FuzzingBrain on OSS-Fuzz, FirmAgent's hybrid fuzz+taint) show findings are far
more reliable when an actual tool runs and produces observable evidence. This
driver runs an operator-configured command inside the project container (a
fuzzer, taint tracer, nuclei, a custom harness, ...), captures its output, and
reports it as an explore result whose description carries an
``[EVIDENCE: command]`` marker. That marker feeds the verification gate
(enhance.verification), so tool-grounded facts earn higher confidence than
narrated ones.

Config (per worker, via env):
    CAIRN_TOOL_CMD   required. Shell command to run. ``{intent_id}`` is
                     substituted if present.
    CAIRN_TOOL_SHELL optional. Shell to use (default ``/bin/sh``).

The driver does not reason, so it has no conclude fallback. Output formatting is
a pure function (``format_tool_fact``) so the contract is unit-tested; the
in-container runner mirrors it.
"""

from __future__ import annotations

import json
import shutil

from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.workers.base import DriverResult, WorkerDriver
from cairn.dispatcher.workers.health import HealthResult

OUTPUT_LIMIT = 4000


def format_tool_fact(cmd: str, returncode: int, stdout: str, stderr: str, *, limit: int = OUTPUT_LIMIT) -> dict:
    """Build the explore JSON payload for a tool run (pure, deterministic).

    Non-zero exit with no output -> rejected (nothing to learn). Otherwise an
    evidence-tagged fact so the verification gate can score it."""
    out = (stdout or "").strip()
    err = (stderr or "").strip()
    combined = out if out else err
    if not combined and returncode != 0:
        return {"accepted": False, "reason": f"tool exited {returncode} with no output"}
    body = combined[:limit]
    if len(combined) > limit:
        body += f"\n...[truncated, {len(combined)} bytes total]"
    description = (
        f"[EVIDENCE: command] `{cmd}` -> exit={returncode}\n"
        f"Observed output:\n{body}"
    )
    return {"accepted": True, "data": {"description": description}}


# Self-contained runner executed inside the container (cairn is not importable
# there). Kept in sync with format_tool_fact above.
_RUNNER = """
import json, os, subprocess, sys
cmd = os.environ.get("CAIRN_TOOL_CMD", "").strip()
intent_id = sys.argv[1] if len(sys.argv) > 1 else ""
shell = os.environ.get("CAIRN_TOOL_SHELL", "/bin/sh")
limit = {limit}
if not cmd:
    print(json.dumps({{"accepted": False, "reason": "CAIRN_TOOL_CMD not set"}}))
    raise SystemExit(0)
cmd = cmd.replace("{{intent_id}}", intent_id)
try:
    p = subprocess.run([shell, "-c", cmd], capture_output=True, text=True)
    rc, out, err = p.returncode, p.stdout or "", p.stderr or ""
except Exception as exc:
    print(json.dumps({{"accepted": False, "reason": f"tool launch failed: {{exc}}"}}))
    raise SystemExit(0)
out, err = out.strip(), err.strip()
combined = out if out else err
if not combined and rc != 0:
    print(json.dumps({{"accepted": False, "reason": f"tool exited {{rc}} with no output"}}))
    raise SystemExit(0)
body = combined[:limit]
if len(combined) > limit:
    body += f"\\n...[truncated, {{len(combined)}} bytes total]"
desc = f"[EVIDENCE: command] `{{cmd}}` -> exit={{rc}}\\nObserved output:\\n{{body}}"
print(json.dumps({{"accepted": True, "data": {{"description": desc}}}}, ensure_ascii=False))
""".strip().format(limit=OUTPUT_LIMIT)


class ToolDriver(WorkerDriver):
    type_name = "tool"

    def supports_conclude(self) -> bool:
        # A tool does not reason; nothing to salvage on timeout.
        return False

    def local_binary(self) -> str | None:
        return "python3"

    def prepare_session(self) -> str | None:
        return None

    def check_health(self, worker: WorkerConfig, *, timeout: float) -> HealthResult:
        if not worker.env.get("CAIRN_TOOL_CMD", "").strip():
            return HealthResult(ok=False, status=400, detail="CAIRN_TOOL_CMD not set")
        if shutil.which("python3") is None:
            return HealthResult(ok=False, status=503, detail="python3 not on PATH")
        return HealthResult(ok=True, status=200, detail="")

    def describe_health(self, worker: WorkerConfig) -> str:
        return "tool driver: checks CAIRN_TOOL_CMD + python3"

    def _argv(self, intent_id: str) -> list[str]:
        return ["python3", "-c", _RUNNER, intent_id]

    def build_execute(self, worker: WorkerConfig, prompt: str, session: str | None) -> DriverResult:
        # prompt (LLM markdown) is intentionally ignored; the tool is the policy.
        intent_id = _intent_id_from_prompt(prompt)
        return DriverResult(argv=self._argv(intent_id), session=session)

    def build_conclude(self, worker: WorkerConfig, prompt: str, session: str) -> list[str]:
        # supports_conclude() is False, so this is never used; keep a safe impl.
        return self._argv(_intent_id_from_prompt(prompt))


def _intent_id_from_prompt(prompt: str) -> str:
    """Best-effort extract an intent id token from the rendered prompt so a
    CAIRN_TOOL_CMD template can target it. Empty string if absent."""
    for line in (prompt or "").splitlines():
        token = line.strip()
        if token.startswith("i") and token[1:].isdigit():
            return token
    return ""
