from __future__ import annotations

from cairn.dispatcher.tasks.common import reflect_on_conclusion
from conftest import FakeClient, make_project


def _client() -> FakeClient:
    return FakeClient(project=make_project())


def test_refuted_conclusion_emits_lesson_hint():
    client = _client()
    reflect_on_conclusion(
        client,
        "proj_001",
        "worker-a",
        "tried the SSRF payload [FALSE-POSITIVE]; egress firewall dropped it",
        intent_description="SSRF to cloud metadata",
        source_fact_ids=["f1"],
    )
    assert len(client.created_hints) == 1
    project_id, content, creator = client.created_hints[0]
    assert project_id == "proj_001"
    assert content.startswith("LESSON:")
    assert "egress firewall" in content
    assert creator == "reflect.worker-a"


def test_verified_conclusion_emits_no_hint():
    client = _client()
    reflect_on_conclusion(
        client,
        "proj_001",
        "worker-a",
        "path traversal confirmed [EVIDENCE: oracle] [REPRODUCED: 2/2]",
        intent_description="exploit traversal",
        source_fact_ids=["f1"],
    )
    assert client.created_hints == []


def test_plain_conclusion_emits_no_hint():
    client = _client()
    reflect_on_conclusion(
        client,
        "proj_001",
        "worker-a",
        "mapped three API endpoints and a login form",
        intent_description="enumerate api",
        source_fact_ids=["origin"],
    )
    assert client.created_hints == []


def test_hook_never_raises_on_bad_client():
    class Boom:
        def create_hint(self, *a, **k):
            raise RuntimeError("network down")

    # must swallow and not propagate
    reflect_on_conclusion(
        Boom(),
        "proj_001",
        "w",
        "nope [REFUTED]",
        intent_description="x",
        source_fact_ids=["f1"],
    )
