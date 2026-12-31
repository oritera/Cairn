"""Failure-to-lesson reflection.

When a worker concludes an intent as a dead end (base Cairn: ``conclude`` writes
a plain fact and stops that branch), the *reason it failed* is lost to the rest
of the search. VulnSage-style reflection turns that failure into a reusable
constraint. Here we render a dead-end conclusion into a structured lesson Hint
that the blackboard absorbs on the next read, so sibling workers do not repeat
the same dead path.

Pure: produces Hint content + a dedupe key; the caller writes it via the normal
hint API. No I/O.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

LESSON_PREFIX = "LESSON"
_STOPWORDS = {
    "the", "a", "an", "to", "of", "and", "or", "for", "with", "on", "in",
    "is", "was", "but", "no", "not", "failed", "because", "this", "that",
}


@dataclass
class Lesson:
    content: str      # ready to store as Hint.content
    dedupe_key: str   # stable hash so the same lesson is not stored twice
    creator: str


def _keywords(text: str, limit: int = 6) -> list[str]:
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9_\-]{2,}", text.lower())
    seen: list[str] = []
    for w in words:
        if w in _STOPWORDS or w in seen:
            continue
        seen.append(w)
        if len(seen) >= limit:
            break
    return seen


def build_lesson(
    *,
    intent_description: str,
    conclusion: str,
    source_fact_ids: list[str],
    worker: str,
) -> Lesson:
    """Render a dead-end conclusion into a lesson Hint.

    The hint is written in an imperative, reusable form ("avoid/notethat ...")
    plus the originating context, so future reasoning can prune the branch.
    """
    intent = (intent_description or "").strip()
    why = (conclusion or "").strip()
    sources = ", ".join(source_fact_ids) if source_fact_ids else "origin"

    content = (
        f"{LESSON_PREFIX}: attempting \"{intent}\" from [{sources}] did not pan out. "
        f"Reason: {why}. "
        f"Do not re-open this exact path; try a different approach or a variant unless new evidence appears."
    )

    key_src = "|".join([intent.lower(), why.lower(), ",".join(sorted(source_fact_ids))])
    dedupe_key = hashlib.sha256(key_src.encode("utf-8")).hexdigest()[:16]

    return Lesson(content=content, dedupe_key=dedupe_key, creator=f"reflect.{worker}")


def is_lesson(hint_content: str) -> bool:
    return hint_content.strip().startswith(LESSON_PREFIX + ":")


def lesson_tags(hint_content: str) -> list[str]:
    """Keywords from a lesson hint, usable to down-weight matching intents."""
    if not is_lesson(hint_content):
        return []
    return _keywords(hint_content)
