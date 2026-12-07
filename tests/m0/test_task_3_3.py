import json
from importlib.util import find_spec

import pytest

from sre_agent.domain.models import Candidate, Coverage, RunContext, RunInput, SourceRecord, ToolResult


START, END = "2026-12-01T04:00:00Z", "2026-12-01T04:10:00Z"


def test_context_module_exists():
    assert find_spec("sre_agent.agent.context") is not None, "bounded work memory is missing"


def case():
    context = RunContext(
        run_id="run", dataset_snapshot_id="case", allowed_services=["checkout", "database"],
        software_version="test",
        request=RunInput(alert_service="checkout", alert="pool", window_start=START, window_end=END),
    )
    candidate = Candidate(
        root_cause_entity="database", granularity="entity", status="insufficient_evidence",
        supporting_evidence_ids=["ev-1"], counter_evidence_ids=["ev-2"], gaps=["index status unknown"],
    )
    observations = [ToolResult(
        status="ok", source="snapshot:case:logs", truncated=True,
        coverage=Coverage(observed=2, expected=4),
        evidence_ids=["ev-1", "ev-2"],
        records=[SourceRecord(
            source_record_id=f"record-{index}", entity="database", event_time=START,
            original_location=f"data:{index}", content={"message": "untrusted noise " * 1500},
        ) for index in (1, 2)],
    )]
    return context, candidate, observations


def test_compacted_context_preserves_evidence_and_limits():
    from sre_agent.agent.context import build_context, estimate_tokens

    context, candidate, observations = case()
    schemas = [{"type": "function", "function": {"name": "read_evidence"}}]
    messages = build_context(context, "VERIFY", [candidate], observations, schemas, limit=4000)
    assert estimate_tokens(messages, schemas) <= 4000
    view = json.loads(messages[-1]["content"])
    assert view["compacted"]
    assert view["hypotheses"][0]["counter_evidence_ids"] == ["ev-2"]
    assert view["hypotheses"][0]["supporting_evidence_ids"] == ["ev-1"]
    assert view["observations"][0]["coverage"]["observed"] == 2
    assert view["observations"][0]["truncated"]
    assert view["unverified_services"] == ["checkout"]
    assert "untrusted noise" not in json.dumps(messages)
    assert "untrusted noise" in observations[0].records[0].content["message"]


def test_irreducible_context_limit_does_not_remove_essential_references():
    from sre_agent.agent.context import ContextLimit, build_context

    context, candidate, observations = case()
    with pytest.raises(ContextLimit):
        build_context(context, "VERIFY", [candidate], observations, [], limit=30)


def test_summary_is_stable_when_duplicate_results_arrive_in_a_different_order():
    from sre_agent.agent.context import build_context

    context, candidate, observations = case()
    observations.append(ToolResult(status="unavailable", source="snapshot:case:diagnostics"))
    assert build_context(context, "VERIFY", [candidate], observations, [], limit=3500) == build_context(
        context, "VERIFY", [candidate], list(reversed(observations)), [], limit=3500,
    )
