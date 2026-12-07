import json

from test_evidence_followup import trace_case
from test_metric_semantics import metric_context
from sre_agent.domain.models import TimeWindow


def test_prepared_trace_queries_keep_baseline_and_incident_errors(tmp_path):
    reader = trace_case(tmp_path, 90)
    path = tmp_path / "c/traces.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        row["content"]["phase"] = "abnormal" if row["content"]["trace_id"] == "1" else "normal"
        row["content"]["status_code"] = "Error" if row["content"]["phase"] == "abnormal" else "Unset"
        row["content"]["span_name"] = "buy"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert callable(getattr(reader, "prepare_traces", None)), "trace preparation is missing"
    preparation = reader.prepare_traces("c")
    assert preparation["status"] == "ok" and preparation["records"] == 6
    context = metric_context(reader)
    result = reader.read(context, "traces", "middle", TimeWindow(start=1700000000, end=1700000120))
    assert {r.content["phase"] for r in result.records} == {"normal", "abnormal"}
    assert result.coverage.observed == 4
    assert reader.prepare_traces("c")["reused"]
    # A changed input invalidates the prepared snapshot.
    path.write_text("".join(json.dumps(row) + "\n" for row in rows[:1]))
    assert reader.prepare_traces("c")["records"] == 1


def test_trace_preparation_failure_keeps_actual_status(tmp_path):
    reader = trace_case(tmp_path, 90)
    assert callable(getattr(reader, "prepare_traces", None)), "trace preparation is missing"
    assert reader.prepare_traces("c", max_records=1)["status"] == "error"
    ticks = iter(range(100))
    reader.clock = lambda: next(ticks) * 10
    assert reader.prepare_traces("c", timeout=1)["status"] == "timeout"


def test_new_strategy_prepares_traces_through_the_normal_entry(tmp_path):
    from test_investigation_flow import coverage_run
    row = coverage_run(trace_case(tmp_path, 90))
    assert row.get("trace_preparation", {}).get("status") == "ok"
    assert row["trace_preparation"]["elapsed_seconds"] >= 0


def test_trace_pair_tool_returns_readable_normal_and_incident_pairs(tmp_path):
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry
    reader = trace_case(tmp_path, 90)
    reader.prepare_traces("c")
    tools = ToolRegistry(metric_context(reader), reader, ledger=EvidenceLedger(), ranked=True,
                         followup=True, semantic_metrics=True)
    result = tools.dispatch("inspect_trace_changes", {"service": "edge"})
    assert result.status == "ok"
    assert {r.entity for r in result.records} == {"edge", "middle"}
    assert {r.content["trace_id"] for r in result.records} == {"0", "1"}
    for ref, record in zip(result.evidence_ids, result.records):
        reread = tools.dispatch("read_evidence", {"evidence_id": ref})
        assert reread.records == (record,)
    assert tools.dispatch("inspect_trace_changes", {"service": "forbidden"}).status == "rejected"


def test_preparation_time_is_part_of_the_investigation_deadline(tmp_path):
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.report import ReportPublisher
    from sre_agent.agent.scripted import ScriptedModel
    from sre_agent.agent.strategies import DynamicStrategy
    from sre_agent.domain.ports import ToolAction
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry
    reader = trace_case(tmp_path, 90)
    context = metric_context(reader)
    ledger = EvidenceLedger()
    runner = InvestigationRunner(context, ToolRegistry(context, reader, ledger=ledger, ranked=True),
        ScriptedModel([]), ReportPublisher(ledger), clock=lambda: 180)
    outcome = runner.run(DynamicStrategy(ToolAction(name="rank_metrics", arguments={})), started_at=0)
    assert outcome.stop_reason == "execution_deadline"
    assert not outcome.model_attempts


def test_new_strategy_collects_comparable_pairs_and_keeps_them_when_compacted(tmp_path):
    from test_investigation_flow import coverage_run
    from sre_agent.agent.context import build_context, estimate_tokens
    from sre_agent.domain.models import ToolResult
    reader = trace_case(tmp_path, 90)
    row = coverage_run(reader)
    events = [e for e in row["events"] if e["next_check"]
              and e["next_check"]["name"] == "inspect_trace_changes"]
    assert len(events) == 1 and events[0]["result"]["status"] == "ok"
    result = ToolResult.model_validate(events[0]["result"])
    # Force the full observation out while keeping a bounded trace summary.
    padded = result.model_copy(update={"records": tuple(r.model_copy(update={
        "content": r.content | {"unused": "x" * 6000}}) for r in result.records)})
    context = metric_context(reader)
    messages = build_context(context, "VERIFY", [], [padded], [], limit=6000)
    state = json.loads(messages[1]["content"])
    assert state["compacted"]
    assert state["observations"][0]["trace_samples"][0]["span_id"]
    assert {s["trace_id"] for s in state["observations"][0]["trace_samples"]} == {"0", "1"}
    assert estimate_tokens(messages, []) <= 6000


def test_paired_baseline_does_not_inherit_the_new_index(tmp_path):
    from test_investigation_flow import coverage_run
    reader = trace_case(tmp_path, 90)
    coverage_run(reader)
    assert reader.trace_indexes
    coverage_run(reader, method="B2-dependency")
    assert not reader.trace_indexes


def test_trace_index_preparation_has_a_byte_limit(tmp_path):
    reader = trace_case(tmp_path, 90)
    assert reader.prepare_traces("c", max_bytes=1)["status"] == "error"


def test_dependency_lookup_only_decodes_caller_and_direct_child_spans(tmp_path):
    from time import monotonic
    reader = trace_case(tmp_path, 90)
    path = tmp_path / "c/traces.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    noise = dict(rows[1], source_record_id="grandchild", entity="storage")
    noise["content"] = dict(rows[1]["content"], span_id="grandchild", parent_span_id="a", parent_service="middle")
    path.write_text("".join(json.dumps(row) + "\n" for row in [*rows, noise]))
    reader.prepare_traces("c")
    context = metric_context(reader)
    records = list(reader.trace_indexes["c"].related("edge", TimeWindow(
        start=1700000000, end=1700000120), context.allowed_services, monotonic()+3, monotonic))
    assert {r.entity for r in records} == {"edge", "middle"}
