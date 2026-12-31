"""DAG helpers over the Fact/Intent blackboard.

The blackboard is a directed graph: ``origin`` and ``goal`` are reserved Facts,
every Intent is a hyper-edge ``from_ (list[fact]) -> to (fact | None)``. These
helpers derive structural signal (depth from origin, whether a fact is on a path
toward goal) that the selection/scoring layer uses to steer search.

Pure: operates only on the server pydantic models, no I/O.
"""

from __future__ import annotations

from collections import deque
from typing import Iterable

from cairn.server.models import Fact, Intent

ORIGIN = "origin"
GOAL = "goal"


def concluded_edges(intents: Iterable[Intent]) -> list[Intent]:
    """Intents that produced a Fact (``to`` set) -- the realized graph edges."""
    return [i for i in intents if i.to is not None]


def compute_depths(facts: Iterable[Fact], intents: Iterable[Intent]) -> dict[str, int]:
    """BFS depth of each Fact from ``origin`` along concluded intent edges.

    A concluded intent ``from=[a,b] -> c`` means c is reachable once all its
    sources are reached; depth(c) = 1 + max(depth(sources)). Facts not yet
    reachable from origin (e.g. ``goal`` before completion) get depth -1.
    """
    fact_ids = {f.id for f in facts}
    edges = concluded_edges(intents)
    depth: dict[str, int] = {fid: -1 for fid in fact_ids}
    if ORIGIN in depth:
        depth[ORIGIN] = 0

    # Iterate to a fixed point: an edge fires once all its sources have a depth.
    changed = True
    guard = 0
    max_iters = len(edges) + 2
    while changed and guard <= max_iters:
        changed = False
        guard += 1
        for e in edges:
            if e.to is None or e.to not in depth:
                continue
            src_depths = [depth.get(s, -1) for s in e.from_]
            if not src_depths or any(d < 0 for d in src_depths):
                continue
            candidate = 1 + max(src_depths)
            cur = depth[e.to]
            if cur < 0 or candidate < cur:
                depth[e.to] = candidate
                changed = True
    return depth


def intent_source_depth(intent: Intent, depths: dict[str, int]) -> int:
    """Depth of an open intent = max depth of its source facts (how far into the
    search its launch point already is). Unreached sources -> -1."""
    src = [depths.get(s, -1) for s in intent.from_]
    if not src or any(d < 0 for d in src):
        return -1
    return max(src)


def fact_explored_count(fact_id: str, intents: Iterable[Intent]) -> int:
    """How many intents already branch out of this fact (breadth pressure)."""
    return sum(1 for i in intents if fact_id in i.from_)
