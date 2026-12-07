import json
from importlib.util import find_spec
from pathlib import Path
from subprocess import run
from sys import executable

import pytest

from sre_agent.agent.scripted import ScriptedModel
from sre_agent.domain.models import BudgetConfig, Candidate, FinalReport, RunContext, RunInput
from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry
from sre_agent.tools.snapshots import SnapshotReader


ROOT = Path(__file__).resolve().parents[2]
START, END = "2026-12-01T04:00:00Z", "2026-12-01T04:10:00Z"


def test_investigation_runner_is_discoverable():
    assert find_spec("sre_agent.agent.runner") is not None, "investigation runner is missing"


@pytest.fixture(scope="module")
def observations(tmp_path_factory):
    output = tmp_path_factory.mktemp("runner-fixtures") / "generated"
    run([executable, str(ROOT / "scripts/build_dev_snapshots.py"), "--output", str(output)],
        check=True, timeout=15, cwd=ROOT)
    root = output / "observations"
    with (root / "l0-004" / "diagnostics.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({
            "source_record_id": "d-index", "entity": "database", "event_time": START,
            "content": {"matching_index": True, "query_id": "q17"},
            "original_location": "synthetic:d-index",
        }) + "\n")
    return root


def make_context(**limits):
    return RunContext(
        run_id="run-1", dataset_snapshot_id="l0-004", software_version="test",
        allowed_services=["checkout", "database"],
        request=RunInput(alert_service="checkout", alert="pool alert", window_start=START, window_end=END),
        budget=BudgetConfig(**limits),
    )


def response(output):
    return GenerationResponse(output=output, usage=TokenUsage(input_tokens=7, output_tokens=3))


def action(name, **arguments):
    return response(ToolAction(name=name, arguments={
        "service": "database", "window_start": START, "window_end": END,
    } | arguments))


def candidate(mechanism, **fields):
    return Candidate(
        root_cause_entity="database", granularity="mechanism",
        mechanism=mechanism, status="insufficient_evidence", **fields,
    )


def publisher(calls):
    def publish(context, candidates, results, stop_reason):
        calls.append((context, candidates, results, stop_reason))
        return FinalReport(alert_summary=context.request.alert, checked_services=("database",),
                           findings=(), status="insufficient_evidence", stop_reason=stop_reason)
    return publish


def test_b1_fixed_path_uses_shared_publication_with_raw_candidate(observations):
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.strategies import FixedStrategy

    context = make_context()
    tools = ToolRegistry(context, SnapshotReader(observations), ledger=EvidenceLedger())
    expected = candidate("unreturned_connections", gaps=["contradictory return event"])
    calls = []
    result = InvestigationRunner(context, tools, ScriptedModel([response(expected)]), publisher(calls)).run(
        FixedStrategy(target_service="database"),
    )
    assert [event.phase for event in result.events if event.kind == "phase"] == [
        "PLAN", "COLLECT", "VERIFY", "REPORT",
    ]
    assert [attempt.name for attempt in tools.history] == [
        "query_metrics", "query_metrics", "get_db_diagnostics", "search_logs",
    ]
    assert [event.next_check.arguments.get("signal") for event in result.events if event.kind == "check"][:2] == [
        "pool_in_use", "query_latency_ms",
    ]
    assert result.raw_candidate == expected
    assert result.status == "completed" and result.final_report.status == "insufficient_evidence"
    assert len(calls) == 1 and calls[0][1][-1] == expected


def test_b2_preserves_reversal_and_verification_recheck(observations):
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.strategies import DynamicStrategy

    context = make_context()
    tools = ToolRegistry(context, SnapshotReader(observations), ledger=EvidenceLedger())
    initial = candidate("missing_index", gaps=["check the connection lifecycle"])
    scripted = ScriptedModel([
        action("query_metrics", signal="pool_in_use"),
        response(initial),
        action("get_db_diagnostics"),
        action("search_logs"),
    ])
    revised = []

    class UseObservedReferences:
        def generate(self, messages, schemas, remaining_tokens):
            if scripted.remaining:
                return scripted.generate(messages, schemas, remaining_tokens)
            results = json.loads(messages[-1]["content"])["observations"]
            evidence = {
                record["source_record_id"]: evidence_id
                for result in results
                for record, evidence_id in zip(result["records"], result["evidence_ids"], strict=True)
            }
            revised.append(candidate(
                "unreturned_connections", supporting_evidence_ids=(evidence["d1"],),
                counter_evidence_ids=(evidence["d-index"], evidence["l9"]),
                gaps=["return counterevidence unresolved"],
            ))
            return response(revised[-1])

    calls = []
    outcome = InvestigationRunner(context, tools, UseObservedReferences(), publisher(calls)).run(DynamicStrategy())

    assert [event.phase for event in outcome.events if event.kind == "phase"] == [
        "PLAN", "COLLECT", "VERIFY", "COLLECT", "VERIFY", "COLLECT", "VERIFY", "REPORT",
    ]
    checks = [event for event in outcome.events if event.kind == "check"]
    assert checks[-1].purpose == "check the connection lifecycle"
    assert checks[-1].result.status == "ok"
    assert [event.hypotheses[-1] for event in outcome.events if event.kind == "hypothesis"] == [initial, revised[0]]
    assert len(outcome.raw_candidate.counter_evidence_ids) == 2
    assert outcome.final_report.stop_reason
    assert calls[0][1] == (initial, revised[0])


def test_b2_keeps_last_candidate_when_model_budget_does_not_allow_recheck(observations):
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.strategies import DynamicStrategy

    context = make_context(generation_requests=1)
    tools = ToolRegistry(context, SnapshotReader(observations), ledger=EvidenceLedger())
    initial = candidate("missing_index", gaps=["need matching index metadata"])
    scripted = ScriptedModel([response(initial), action("get_db_diagnostics")])
    outcome = InvestigationRunner(context, tools, scripted, publisher([])).run(DynamicStrategy())
    assert outcome.stop_reason == "candidate_ready"
    assert scripted.remaining == 1 and tools.attempts == 0
    assert outcome.raw_candidate.gaps == ("need matching index metadata",)


def test_protocol_failure_is_not_published_as_insufficient_evidence(observations):
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.strategies import DynamicStrategy

    context = make_context()
    tools = ToolRegistry(context, SnapshotReader(observations), ledger=EvidenceLedger())
    calls = []
    outcome = InvestigationRunner(context, tools, ScriptedModel([]), publisher(calls)).run(DynamicStrategy())
    assert outcome.status == "failed"
    assert outcome.stop_reason == "protocol_error"
    assert outcome.final_report is None and not calls


@pytest.mark.parametrize("verify", [False, True])
def test_b2_uses_reserved_candidate_request_after_duplicate_calls(observations, verify):
    from sre_agent.agent.model import ModelProtocolError
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.strategies import DynamicStrategy

    context = make_context(generation_requests=5 if verify else 4)
    tools = ToolRegistry(context, SnapshotReader(observations), ledger=EvidenceLedger())
    observed = action("query_metrics", signal="pool_in_use")
    final = candidate("unreturned_connections", gaps=["more lifecycle evidence is needed"])
    replies = iter([observed, *([response(final)] if verify else []), None, None, response(final)])
    requested_tools = []

    class DuplicateCalls:
        def generate(self, messages, schemas, remaining_tokens):
            requested_tools.append(bool(schemas))
            reply = next(replies)
            if reply is None:
                raise ModelProtocolError("duplicate calls", issue="multiple_tool_calls", usage=observed.usage)
            return reply

    calls = []
    outcome = InvestigationRunner(context, tools, DuplicateCalls(), publisher(calls)).run(DynamicStrategy())
    assert outcome.status == "completed" and outcome.raw_candidate == final
    assert tools.attempts == 1 and len(calls) == 1
    assert requested_tools == [True] * (4 if verify else 3) + [False]
    assert [attempt.protocol_issue for attempt in outcome.model_attempts if attempt.protocol_issue] == [
        "multiple_tool_calls", "multiple_tool_calls",
    ]


def test_b2_reports_the_actual_empty_query_and_reserves_a_candidate_request(observations):
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.strategies import DynamicStrategy

    context = make_context(generation_requests=2)
    tools = ToolRegistry(context, SnapshotReader(observations), ledger=EvidenceLedger())
    check = action("query_metrics", service="checkout", signal="latency")
    final = candidate("unreturned_connections", gaps=["checkout latency was not measured"])

    class ObservesEmpty:
        calls = 0

        def generate(self, messages, schemas, remaining_tokens):
            self.calls += 1
            if self.calls == 1:
                assert schemas
                return check
            assert not schemas
            memory = json.loads(messages[-1]["content"])
            assert memory["checked_queries"] == [{
                "tool": "query_metrics", "arguments": check.output.arguments, "status": "empty", "count": 1,
            }]
            return response(final)

    outcome = InvestigationRunner(context, tools, ObservesEmpty(), publisher([])).run(DynamicStrategy())
    assert outcome.status == "completed" and outcome.raw_candidate == final
    assert tools.attempts == 1 and len(outcome.model_attempts) == 2


def test_b2_stops_repeating_identical_empty_checks_without_refunding_attempts(observations):
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.strategies import DynamicStrategy

    context = make_context()
    tools = ToolRegistry(context, SnapshotReader(observations), ledger=EvidenceLedger())
    empty_query = action("query_metrics", service="checkout", signal="latency")
    final = candidate("unreturned_connections", gaps=["no records returned"])

    class RepeatsEmpty:
        def generate(self, messages, schemas, remaining_tokens):
            if schemas:
                return empty_query
            history = json.loads(messages[-1]["content"])["checked_queries"]
            assert history[0]["count"] == 2 and history[0]["status"] == "empty"
            return response(final)

    outcome = InvestigationRunner(context, tools, RepeatsEmpty(), publisher([])).run(DynamicStrategy())
    assert outcome.raw_candidate == final
    assert tools.attempts == 2 and len(outcome.model_attempts) == 3
