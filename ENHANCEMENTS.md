# Cairn engine enhancements

Five additive upgrades to the state-space search engine, each grounded in 2026
autonomous-vulnerability-discovery research. All changes are additive and
behind safe fallbacks; the base linear behavior is preserved on any error.

Test status: `uv run pytest` → **125 passed** (98 pre-existing + 27 new).

## 1. Difficulty/utility/depth-aware intent selection (tree search)
`enhance/scoring.py`, `enhance/graph.py` → wired in `scheduler/loop.py::_choose_explore_intent`.

Base engine explored the *newest* unclaimed intent (LIFO). It now ranks the open
frontier by a transparent score: progress toward goal (BFS depth from `origin`
over concluded intent edges) + learned utility of the hypothesis class − cheap
difficulty prior − sibling-breadth pressure + mild recency tiebreak. Deterministic;
falls back to "newest" on any error. Motivated by PentestGPT v2's evidence-guided,
difficulty-aware attack-tree search.

## 2. Verifier confidence gate on Facts
`enhance/verification.py` → wired in `tasks/common.py::reflect_on_conclusion`.

Parses evidence markers a worker emits (`[EVIDENCE: oracle|command|...]`,
`[REPRODUCED: n/m]`, `[REFUTED]`) and produces a reproducible confidence score +
status (`verified`/`claimed`/`refuted`). Logged on every conclusion so operators
see which facts are evidence-backed vs narrated. Motivated by Co-RedTeam critic,
CVE-Genie verifier, FuzzingBrain SP-Verifier, VulnSage oracle.

## 3. Reflection: dead-end → reusable lesson Hint
`enhance/reflection.py` + new `client.create_hint` → wired at conclude.

When a worker self-reports a dead end / false positive, a structured `LESSON:`
Hint is written back to the blackboard (deduped). Future reasoning absorbs it on
next read and the selector (#1) down-weights matching branches, so sibling
workers don't re-walk dead paths. Motivated by VulnSage failure-to-constraint
reflection.

## 4. Difficulty estimate (cheap-first)
`scoring.estimate_difficulty` — keyword prior feeding #1. Keeps equal-promise
frontiers biased toward cheaper actions first.

## 5. Tool-grounded worker driver (`type: tool`)
`workers/adapters/tool.py`, registered in `workers/registry.py`.

A non-LLM driver that runs an operator-configured external tool (fuzzer, taint
tracer, nuclei, custom harness) in the project container and reports its output
as an explore result tagged `[EVIDENCE: command]` — which then earns higher
confidence from gate #2. Also formalizes the pluggable-driver abstraction.

Config per worker:
```yaml
- name: fuzzer
  type: tool
  task_types: [explore]
  max_running: 1
  priority: 1
  env:
    CAIRN_TOOL_CMD: "nuclei -silent -u http://{intent_id}"   # {intent_id} substituted
    CAIRN_TOOL_SHELL: "/bin/sh"                                # optional
```

## Files
- `enhance/` — new pure-logic package (graph, scoring, verification, reflection).
- `workers/adapters/tool.py` — new driver.
- touched: `scheduler/loop.py`, `tasks/common.py`, `tasks/explore.py`,
  `protocol/client.py`, `workers/registry.py`, `workers/adapters/__init__.py`,
  `config.py` (WorkerType += "tool").
- tests: `test_enhance.py`, `test_enhance_integration.py`, `test_tool_driver.py`.
