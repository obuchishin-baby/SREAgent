import json

import pytest

from test_evidence_followup import trace_case
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.domain.models import BudgetConfig, Candidate
from sre_agent.domain.ports import GenerationResponse, TokenUsage
from sre_agent.evaluation.public_batch import _run_case


def coverage_run(reader, *, method="B2-coverage", tool_attempts=24):
    response = GenerationResponse(
        output=Candidate(root_cause_entity="edge", granularity="entity", status="insufficient_evidence"),
        usage=TokenUsage(input_tokens=50, output_tokens=10),
    )
    return _run_case(
        {"prompt_version": "ops-lite-v1", "alert_service": "edge", "alert": "errors"},
        reader, ScriptedModel([response] * 2), BudgetConfig(input_tokens=24000, tool_attempts=tool_attempts),
        "c", "coverage-test", {"strategy": method, "knowledge_mode": "off", "knowledge_version": None}, None,
    )


@pytest.mark.parametrize("signal", ["hubble_http_request_duration_p50_seconds", "filesystem_usage"])
@pytest.mark.parametrize("dependency_status", ["empty", "timeout"])
def test_next_candidate_is_queried_before_lead_details(tmp_path, signal, dependency_status):
    reader = trace_case(tmp_path, 90, linked=False)
    path = tmp_path / "c/metrics.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        row["content"]["signal"] = signal
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    if dependency_status == "timeout":
        reader.cases["c"]["modalities"]["traces"] = "timeout"

    row = coverage_run(reader)
    checks = [event for event in row["events"] if event["result"] is not None]
    queries = [event for event in checks if event["next_check"]["name"] == "query_metrics"]
    assert [event["next_check"]["arguments"]["service"] for event in queries[:2]] == ["edge", "middle"]
    second = queries[1]
    assert second["result"]["status"] == "ok"
    assert second["result"]["records"][0]["entity"] == "middle"
    assert second["result"]["evidence_ids"]
    assert checks.index(second) < next(i for i, event in enumerate(checks)
                                      if event["next_check"]["name"] == "inspect_metric_changes")
    dependency = next(event for event in checks if event["next_check"]["name"] == "get_dependencies")
    assert dependency["result"]["status"] == dependency_status


def test_next_candidate_budget_stop_keeps_pending_query(tmp_path):
    row = coverage_run(trace_case(tmp_path, 90), tool_attempts=2)
    assert row["tool_attempts"] == 2
    assert row["stop_reason"] == "tool_attempt_limit"
    pending = [event for event in row["events"] if event["kind"] == "pending"]
    assert pending and pending[0]["next_check"]["arguments"]["service"] == "middle"


def test_coverage_uses_ranking_scope_and_handles_empty_scan(tmp_path):
    reader = trace_case(tmp_path, 90)
    reader.cases["c"]["allowed_services"].remove("middle")
    row = coverage_run(reader)
    queries = [event["next_check"]["arguments"]["service"] for event in row["events"]
               if event["result"] and event["next_check"]["name"] == "query_metrics"]
    assert queries[:2] == ["edge", "storage"]
    assert "middle" not in row["inspected_services"]
    (tmp_path / "c/metrics.jsonl").write_text("")
    row = coverage_run(reader)
    assert row["tool_attempts"] == 1
    assert row["stop_reason"] == "candidate_ready"


def test_next_candidate_empty_query_and_successful_reuse(tmp_path):
    from sre_agent.agent.budget import RunBudget
    from sre_agent.agent.report import ReportPublisher
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.domain.models import RunContext, RunInput
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry

    reader = trace_case(tmp_path, 90)
    context = RunContext(
        run_id="reuse", dataset_snapshot_id="c", software_version="test",
        allowed_services={"edge", "middle"}, request=RunInput(
            alert="errors", alert_service="edge", window_start=1700000000, window_end=1700000120),
    )
    ledger = EvidenceLedger()
    tools = ToolRegistry(context, reader, ledger=ledger, ranked=True)
    ranking = tools.dispatch("rank_metrics", {})
    runner = InvestigationRunner(context, tools, ScriptedModel([]), ReportPublisher(ledger))
    runner.budget = RunBudget(context.budget)
    midpoint = context.request.window_start + (context.request.window_end - context.request.window_start) / 2
    runner._check_next_candidate(ranking.records, midpoint)
    first = runner.results[-1]
    assert first.status == "ok" and first.records[0].entity == "middle"
    attempts = tools.attempts
    runner._check_next_candidate(ranking.records, midpoint)
    assert tools.attempts == attempts
    assert tools.dispatch("read_evidence", {"evidence_id": first.evidence_ids[0]}).records == first.records
    (tmp_path / "c/metrics.jsonl").write_text("")
    runner.events.clear()
    runner._check_next_candidate(ranking.records, midpoint)
    assert runner.results[-1].status == "empty"
