import pytest

from test_evidence_followup import trace_case
from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.runner import InvestigationRunner
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.agent.strategies import DynamicStrategy
from sre_agent.domain.models import BudgetConfig, Candidate, RunContext, RunInput
from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry


def test_final_context_elides_background_review_roles_but_keeps_decisive_feedback():
    import json
    from sre_agent.agent.context import build_context, estimate_tokens

    context = RunContext(run_id="review-context", dataset_snapshot_id="c", software_version="test",
        allowed_services={"edge"}, request=RunInput(alert="errors", alert_service="edge",
        window_start=1700000000, window_end=1700000120))
    feedback = {"status": "unsupported", "issues": [{"code": "missing_linked_trace_pairs"}],
                "evidence_roles": [{"claim": "finding", "evidence_id": f"ev-{i}", "role": "background"}
                                   for i in range(103)] +
                                  [{"claim": "finding", "evidence_id": "ev-decisive", "role": "counter"}]}
    minimal = build_context(context, "VERIFY", [], [], [], limit=100_000,
                            evidence_review=feedback | {"evidence_roles": feedback["evidence_roles"][-1:]})
    limit = estimate_tokens(minimal, []) + 200
    messages = build_context(context, "VERIFY", [], [], [], limit=limit, evidence_review=feedback)
    review = json.loads(messages[1]["content"])["evidence_review"]
    assert review["issues"] == feedback["issues"]
    assert review["evidence_roles"] == feedback["evidence_roles"][-1:]
    assert review["context_omitted_background_roles"] == 103


@pytest.mark.parametrize("input_limit,expected_candidate", [(5000, True), (100, False)])
def test_collection_context_overflow_attempts_only_one_budgeted_final_judgment(tmp_path, input_limit, expected_candidate):
    reader = trace_case(tmp_path, 90)
    context = RunContext(run_id="context-finalization", dataset_snapshot_id="c", software_version="test",
        allowed_services={"edge", "middle", "storage"}, budget=BudgetConfig(input_tokens=input_limit),
        request=RunInput(alert="errors", alert_service="edge", window_start=1700000000, window_end=1700000120))
    ledger = EvidenceLedger()
    tools = ToolRegistry(context, reader, ledger=ledger, ranked=True, followup=True, semantic_metrics=True)
    response = GenerationResponse(output=Candidate(root_cause_entity="middle", granularity="entity",
        status="insufficient_evidence"), usage=TokenUsage(input_tokens=100, output_tokens=20))
    outcome = InvestigationRunner(context, tools, ScriptedModel([response]), ReportPublisher(ledger)).run(
        DynamicStrategy(ToolAction(name="query_traces", arguments={"service": "edge",
            "window_start": context.request.window_start.isoformat(),
            "window_end": context.request.window_end.isoformat()})))
    assert (outcome.raw_candidate is not None) == expected_candidate
    assert len(outcome.model_attempts) == int(expected_candidate)
    assert tools.attempts == 1
    assert any(event.kind == "finalize" and event.stop_reason == "collection_context_limit"
               for event in outcome.events)
    assert outcome.stop_reason == ("candidate_ready" if expected_candidate else "context_limit")


def test_rank_detail_elision_preserves_source_coverage_counterrefs_and_readback():
    import json
    from sre_agent.agent.context import build_context
    from sre_agent.domain.models import Coverage, SourceRecord, TimeWindow, ToolResult

    window = TimeWindow(start=1700000000, end=1700000120)
    context = RunContext(run_id="rank-summary", dataset_snapshot_id="c", software_version="test",
        allowed_services={"edge"}, request=RunInput(alert="errors", alert_service="edge",
        window_start=window.start, window_end=window.end))
    result = ToolResult(status="ok", source="snapshot:c:metric_ranking", query_window=window,
        coverage=Coverage(observed=3, expected=3, window=window), records=[
            SourceRecord(source_record_id=f"r{n}", entity="edge", validity=window,
                original_location="metrics.jsonl", content={"signal": f"signal-{n}", "before": 1,
                    "after": 2, "dimensions": {"path": "x" * 1000}}) for n in range(3)])
    ledger = EvidenceLedger()
    refs = ledger.add_result(context, result)
    result = result.model_copy(update={"evidence_ids": refs})
    candidate = Candidate(root_cause_entity="edge", granularity="entity", status="insufficient_evidence",
        supporting_evidence_ids=[refs[0]], counter_evidence_ids=[refs[2]], gaps=["Check competing signals"])
    messages = build_context(context, "VERIFY", [candidate], [result], [], limit=4600)
    state = json.loads(messages[1]["content"])
    summary = state["observations"][0]
    assert len(summary["ranked_metrics"]) < 3
    assert summary["truncated"] is False
    assert summary["context_omitted_evidence_ids"]
    assert summary["coverage"]["observed"] == 3
    assert state["hypotheses"][0]["counter_evidence_ids"] == [refs[2]]
    assert set(summary["evidence_ids"]) == set(refs)
    assert all(ledger.read(context, ref) is not None for ref in refs)
