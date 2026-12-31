"""Difficulty/utility/depth aware intent frontier ranking.

Base Cairn dispatches the *newest* unclaimed intent (``max(created_at)``), a
LIFO frontier. 2026 pentest-agent work (PentestGPT v2's evidence-guided,
difficulty-aware attack-tree search) shows the *selection policy* is a bigger
lever than the model. This module scores the open frontier so the dispatcher
expands the most promising intent next, while keeping exploration pressure so it
does not tunnel.

Score (higher = expand sooner):

    score = w_depth   * depth_norm          # progress toward goal
          + w_utility * utility             # learned payoff of this hypothesis class
          - w_diff    * difficulty          # cheap-first within equal promise
          - w_breadth * sibling_pressure    # spread out, avoid over-exploiting one fact
          + w_recency * recency_norm         # mild LIFO tiebreak (keeps base behavior)

All weights are configurable; defaults keep behavior close to base when no
utility signal is available. Deterministic: ties broken by created_at then id.
Pure: no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from cairn.enhance import graph
from cairn.server.models import Fact, Intent

# Keyword buckets for a cheap, dependency-free difficulty estimate. This is a
# heuristic prior only; a learned utility map (below) dominates once populated.
_HARD_HINTS = (
    "race", "deserial", "smuggl", "sandbox", "kernel", "heap", "rop",
    "cryptograph", "timing", "side channel", "use-after-free", "uaf",
)
_EASY_HINTS = (
    "enumerate", "list", "read", "fetch", "fingerprint", "version",
    "default cred", "directory", "header", "banner",
)


@dataclass(frozen=True)
class ScoreWeights:
    depth: float = 1.0
    utility: float = 1.5
    difficulty: float = 0.5
    breadth: float = 0.4
    recency: float = 0.25


@dataclass
class IntentScore:
    intent_id: str
    score: float
    depth: int
    difficulty: float
    utility: float
    sibling_pressure: int
    parts: dict[str, float] = field(default_factory=dict)


def estimate_difficulty(description: str) -> float:
    """0.0 (trivial) .. 1.0 (hard) prior from the intent text. Heuristic."""
    text = description.lower()
    score = 0.5
    for kw in _HARD_HINTS:
        if kw in text:
            score += 0.15
    for kw in _EASY_HINTS:
        if kw in text:
            score -= 0.15
    return max(0.0, min(1.0, score))


def _utility_for(description: str, utility: dict[str, float]) -> float:
    """Longest-substring match of the intent text against learned utility tags.
    ``utility`` maps a lowercase tag -> payoff in roughly [-1, 1]."""
    if not utility:
        return 0.0
    text = description.lower()
    best = 0.0
    best_len = -1
    for tag, val in utility.items():
        t = tag.lower()
        if t and t in text and len(t) > best_len:
            best, best_len = val, len(t)
    return best


def score_intents(
    facts: list[Fact],
    all_intents: list[Intent],
    open_intents: list[Intent],
    *,
    utility: dict[str, float] | None = None,
    weights: ScoreWeights | None = None,
) -> list[IntentScore]:
    """Score ``open_intents`` (unclaimed, ``to is None``) against the whole graph."""
    weights = weights or ScoreWeights()
    utility = utility or {}
    depths = graph.compute_depths(facts, all_intents)
    max_depth = max((d for d in depths.values() if d >= 0), default=0)
    max_siblings = 1
    for oi in open_intents:
        for s in oi.from_:
            max_siblings = max(max_siblings, graph.fact_explored_count(s, all_intents))

    # recency normalization by position in created order (stable, no parsing)
    order = sorted(open_intents, key=lambda i: (i.created_at, i.id))
    recency_rank = {i.id: idx for idx, i in enumerate(order)}
    denom_rank = max(1, len(order) - 1)

    results: list[IntentScore] = []
    for oi in open_intents:
        d = graph.intent_source_depth(oi, depths)
        depth_norm = (d / max_depth) if (max_depth > 0 and d >= 0) else 0.0
        diff = estimate_difficulty(oi.description)
        util = _utility_for(oi.description, utility)
        siblings = max((graph.fact_explored_count(s, all_intents) for s in oi.from_), default=0)
        sib_norm = siblings / max_siblings
        recency_norm = recency_rank[oi.id] / denom_rank  # newer -> higher

        parts = {
            "depth": weights.depth * depth_norm,
            "utility": weights.utility * util,
            "difficulty": -weights.difficulty * diff,
            "breadth": -weights.breadth * sib_norm,
            "recency": weights.recency * recency_norm,
        }
        total = sum(parts.values())
        results.append(
            IntentScore(
                intent_id=oi.id,
                score=total,
                depth=d,
                difficulty=diff,
                utility=util,
                sibling_pressure=siblings,
                parts=parts,
            )
        )
    return results


def rank_frontier(
    facts: list[Fact],
    all_intents: list[Intent],
    open_intents: list[Intent],
    *,
    utility: dict[str, float] | None = None,
    weights: ScoreWeights | None = None,
) -> list[Intent]:
    """Return ``open_intents`` ordered best-first. Deterministic tiebreak."""
    if not open_intents:
        return []
    scores = {s.intent_id: s for s in score_intents(
        facts, all_intents, open_intents, utility=utility, weights=weights
    )}
    return sorted(
        open_intents,
        key=lambda i: (-scores[i.id].score, i.created_at, i.id),
    )


def best_intent(
    facts: list[Fact],
    all_intents: list[Intent],
    open_intents: list[Intent],
    *,
    utility: dict[str, float] | None = None,
    weights: ScoreWeights | None = None,
) -> Intent | None:
    ranked = rank_frontier(facts, all_intents, open_intents, utility=utility, weights=weights)
    return ranked[0] if ranked else None
