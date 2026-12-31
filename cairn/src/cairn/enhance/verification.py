"""Confidence gate for Facts.

Base Cairn trusts whatever a worker concludes: a conclusion becomes a Fact with
no notion of evidence strength. The strongest 2026 systems (Co-RedTeam critic,
CVE-Genie verifier, FuzzingBrain SP-Verifier, VulnSage oracle) only let a
candidate finding "stand" once a separate check reproduces it. This module is
the pure-logic core of that gate: classify a candidate Fact by the evidence its
description carries, and decide whether to promote it to ``verified``.

It does NOT execute anything itself -- the reproduction/oracle step is a worker
concern. Here we (a) parse structured evidence markers a worker is prompted to
emit, (b) produce a reproducible confidence score, (c) gate promotion. Pure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

# Evidence markers a verifier worker is asked to append to a candidate fact, e.g.
#   "[EVIDENCE: command] curl ... -> HTTP 200, wrote /tmp/poc"
#   "[REPRODUCED: 2/2]"
_EVIDENCE_RE = re.compile(r"\[evidence:\s*([a-z_]+)\]", re.IGNORECASE)
_REPRODUCED_RE = re.compile(r"\[reproduced:\s*(\d+)\s*/\s*(\d+)\]", re.IGNORECASE)
_REFUTED_RE = re.compile(r"\[(refuted|false[-_ ]?positive|not[-_ ]?reproduced)\]", re.IGNORECASE)

# Evidence kinds ranked by how independently they confirm a finding.
_EVIDENCE_WEIGHT = {
    "oracle": 0.5,      # an automated oracle / flag check fired
    "exploit": 0.45,    # a working PoC/exploit ran
    "command": 0.3,     # a concrete command + observed output
    "response": 0.25,   # a captured server response
    "artifact": 0.25,   # a written/read file, dropped artifact
    "log": 0.15,        # a log line
    "observation": 0.1, # a plain narrated observation
}


class VerificationStatus(str, Enum):
    VERIFIED = "verified"   # reproduced / oracle-backed: safe to build on
    CLAIMED = "claimed"     # plausible but unproven: keep, flag low confidence
    REFUTED = "refuted"     # worker self-reported false positive: do not build on


@dataclass
class VerificationResult:
    status: VerificationStatus
    confidence: float  # 0.0 .. 1.0
    reproduced: tuple[int, int] | None = None  # (successes, attempts)
    evidence_kinds: list[str] = field(default_factory=list)
    rationale: str = ""


def assess(description: str, *, promote_threshold: float = 0.6) -> VerificationResult:
    """Classify a candidate fact's evidence and compute a reproducible score."""
    text = description or ""

    if _REFUTED_RE.search(text):
        return VerificationResult(
            status=VerificationStatus.REFUTED,
            confidence=0.0,
            rationale="explicit refutation / false-positive marker",
        )

    kinds = [k.lower() for k in _EVIDENCE_RE.findall(text)]
    evidence_conf = min(0.8, sum(_EVIDENCE_WEIGHT.get(k, 0.1) for k in kinds))

    reproduced: tuple[int, int] | None = None
    repro_conf = 0.0
    m = _REPRODUCED_RE.search(text)
    if m:
        ok, total = int(m.group(1)), int(m.group(2))
        if total > 0:
            reproduced = (ok, total)
            # 2/2 is the strong signal base Cairn's own flow leans on.
            repro_conf = 0.6 * (ok / total) * min(1.0, total / 2)

    confidence = round(min(1.0, evidence_conf + repro_conf), 3)

    if reproduced is not None and reproduced[0] == 0:
        return VerificationResult(
            status=VerificationStatus.REFUTED,
            confidence=0.0,
            reproduced=reproduced,
            evidence_kinds=kinds,
            rationale="zero successful reproductions",
        )

    status = (
        VerificationStatus.VERIFIED
        if confidence >= promote_threshold
        else VerificationStatus.CLAIMED
    )
    return VerificationResult(
        status=status,
        confidence=confidence,
        reproduced=reproduced,
        evidence_kinds=kinds,
        rationale=f"evidence={kinds or 'none'} reproduced={reproduced}",
    )


def should_promote(result: VerificationResult) -> bool:
    return result.status is VerificationStatus.VERIFIED
