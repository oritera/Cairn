"""Cairn enhancement package.

Additive, research-driven upgrades to the base engine. Every module here is
pure logic (no network / container / LLM dependency) so it is unit-testable in
isolation and safe to wire into the dispatcher behind small, reversible hooks.

Advancements (grounded in 2026 autonomous-vuln-discovery literature):
  * scoring     -- difficulty/utility/depth aware intent frontier ranking
                   (tree-search style selection instead of "pick newest").
  * verification-- confidence gate so a Fact is only "confirmed" with evidence,
                   mirroring verifier/critic agents (Co-RedTeam, CVE-Genie).
  * reflection  -- turn a dead-end conclusion into a reusable lesson Hint
                   (VulnSage-style failure-to-constraint feedback).
  * graph       -- shared DAG helpers (origin->goal depth) used by the above.
"""

from __future__ import annotations

__all__ = ["scoring", "verification", "reflection", "graph"]
