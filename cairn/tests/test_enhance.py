from __future__ import annotations

from cairn.enhance import graph, reflection, scoring, verification
from cairn.enhance.scoring import ScoreWeights
from cairn.enhance.verification import VerificationStatus
from cairn.server.models import Fact, Intent


def _fact(fid: str) -> Fact:
    return Fact(id=fid, description=f"fact {fid}")


def _intent(
    iid: str,
    frm: list[str],
    to: str | None,
    desc: str = "do thing",
    created_at: str = "2026-01-01T00:00:00Z",
) -> Intent:
    return Intent(
        id=iid,
        **{"from": frm},
        to=to,
        description=desc,
        creator="w",
        worker=None,
        last_heartbeat_at=None,
        created_at=created_at,
        concluded_at=None,
    )


# ---------------------------------------------------------------- graph

def test_compute_depths_linear_chain():
    facts = [_fact("origin"), _fact("f1"), _fact("f2"), _fact("goal")]
    intents = [
        _intent("i1", ["origin"], "f1"),
        _intent("i2", ["f1"], "f2"),
    ]
    depths = graph.compute_depths(facts, intents)
    assert depths["origin"] == 0
    assert depths["f1"] == 1
    assert depths["f2"] == 2
    assert depths["goal"] == -1  # not yet reached


def test_compute_depths_join_takes_max_source():
    facts = [_fact("origin"), _fact("a"), _fact("b"), _fact("c")]
    intents = [
        _intent("i1", ["origin"], "a"),
        _intent("i2", ["a"], "b"),
        _intent("i3", ["origin", "b"], "c"),  # depth = 1 + max(0, 2) = 3
    ]
    depths = graph.compute_depths(facts, intents)
    assert depths["c"] == 3


def test_fact_explored_count():
    intents = [
        _intent("i1", ["origin"], None),
        _intent("i2", ["origin"], None),
        _intent("i3", ["f1"], None),
    ]
    assert graph.fact_explored_count("origin", intents) == 2
    assert graph.fact_explored_count("f1", intents) == 1


# ---------------------------------------------------------------- scoring

def test_difficulty_hard_vs_easy():
    assert scoring.estimate_difficulty("enumerate users and list headers") < 0.5
    assert scoring.estimate_difficulty("exploit a race condition in deserialization") > 0.5


def test_rank_prefers_deeper_progress():
    # Two open intents: one launches from a deep fact, one from origin.
    facts = [_fact("origin"), _fact("deep")]
    concluded = [_intent("c1", ["origin"], "deep")]
    shallow = _intent("open_shallow", ["origin"], None, created_at="2026-01-01T00:00:02Z")
    deep = _intent("open_deep", ["deep"], None, created_at="2026-01-01T00:00:01Z")
    allints = concluded + [shallow, deep]
    ranked = scoring.rank_frontier(facts, allints, [shallow, deep])
    assert ranked[0].id == "open_deep"  # depth beats recency


def test_utility_map_steers_selection():
    facts = [_fact("origin")]
    a = _intent("a", ["origin"], None, desc="try sql injection on login")
    b = _intent("b", ["origin"], None, desc="read the version banner")
    allints = [a, b]
    # No utility -> easy 'read banner' ranks at least as high as injection.
    base = scoring.rank_frontier(facts, allints, [a, b])
    # With learned high payoff for sqli, it should come first.
    ranked = scoring.rank_frontier(
        facts, allints, [a, b], utility={"sql injection": 0.9}
    )
    assert ranked[0].id == "a"
    assert base is not None


def test_rank_is_deterministic_tiebreak():
    facts = [_fact("origin")]
    a = _intent("a", ["origin"], None, desc="same", created_at="2026-01-01T00:00:00Z")
    b = _intent("b", ["origin"], None, desc="same", created_at="2026-01-01T00:00:00Z")
    r1 = [i.id for i in scoring.rank_frontier(facts, [a, b], [a, b])]
    r2 = [i.id for i in scoring.rank_frontier(facts, [b, a], [b, a])]
    # order of the input list must not change the result (determinism)
    assert r1 == r2


def test_best_intent_empty():
    assert scoring.best_intent([], [], []) is None


def test_custom_weights_depth_off_falls_back_to_recency():
    facts = [_fact("origin"), _fact("deep")]
    concluded = [_intent("c1", ["origin"], "deep")]
    shallow = _intent("open_shallow", ["origin"], None, created_at="2026-01-01T00:00:02Z")
    deep = _intent("open_deep", ["deep"], None, created_at="2026-01-01T00:00:01Z")
    allints = concluded + [shallow, deep]
    w = ScoreWeights(depth=0.0, utility=0.0, difficulty=0.0, breadth=0.0, recency=1.0)
    ranked = scoring.rank_frontier(facts, allints, [shallow, deep], weights=w)
    assert ranked[0].id == "open_shallow"  # newest wins when only recency counts


# ---------------------------------------------------------------- verification

def test_verify_reproduced_oracle_promotes():
    r = verification.assess(
        "path traversal confirmed [EVIDENCE: oracle] [EVIDENCE: command] [REPRODUCED: 2/2]"
    )
    assert r.status is VerificationStatus.VERIFIED
    assert r.confidence >= 0.6
    assert r.reproduced == (2, 2)
    assert verification.should_promote(r)


def test_verify_narration_only_stays_claimed():
    r = verification.assess("probably vulnerable, looks like it might allow access")
    assert r.status is VerificationStatus.CLAIMED
    assert not verification.should_promote(r)


def test_verify_explicit_false_positive_refuted():
    r = verification.assess("tried the payload [FALSE-POSITIVE] server rejected it")
    assert r.status is VerificationStatus.REFUTED
    assert r.confidence == 0.0


def test_verify_zero_reproductions_refuted():
    r = verification.assess("[EVIDENCE: command] attempted [REPRODUCED: 0/3]")
    assert r.status is VerificationStatus.REFUTED


# ---------------------------------------------------------------- reflection

def test_build_lesson_shape_and_dedupe():
    l1 = reflection.build_lesson(
        intent_description="exploit SSRF to reach metadata",
        conclusion="egress firewall blocks 169.254.169.254",
        source_fact_ids=["f3", "f1"],
        worker="claude-a",
    )
    assert reflection.is_lesson(l1.content)
    assert "egress firewall" in l1.content
    assert l1.creator == "reflect.claude-a"
    # same inputs (order-independent sources) -> same dedupe key
    l2 = reflection.build_lesson(
        intent_description="exploit SSRF to reach metadata",
        conclusion="egress firewall blocks 169.254.169.254",
        source_fact_ids=["f1", "f3"],
        worker="codex-b",
    )
    assert l1.dedupe_key == l2.dedupe_key


def test_lesson_tags_extracts_keywords():
    l = reflection.build_lesson(
        intent_description="bruteforce admin login",
        conclusion="account lockout after 5 attempts",
        source_fact_ids=["f1"],
        worker="w",
    )
    tags = reflection.lesson_tags(l.content)
    assert "lockout" in tags or "bruteforce" in tags
    assert reflection.lesson_tags("just a normal hint") == []
