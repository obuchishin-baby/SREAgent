import json

import pytest

from test_evidence_followup import trace_case
from test_metric_semantics import metric_context
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry


def three_service_chain(tmp_path, *, record_limit=20, oversized=False, single_pair=False,
                        second_operation=False, payload_padding=0):
    reader = trace_case(tmp_path, 90)
    path = tmp_path / "c/traces.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if single_pair:
        rows = [row for row in rows if row["content"]["span_id"] != "b"]
    extra = []
    for row in rows:
        row["content"]["span_name"] = "buy" if row["entity"] == "edge" else "app-call"
        row["content"]["phase"] = "normal" if row["content"]["trace_id"] == "0" else "abnormal"
        row["content"]["status_code"] = "Unset" if row["content"]["phase"] == "normal" else "Error"
        if oversized and row["entity"] == "middle" and row["content"]["phase"] == "normal":
            row["content"]["padding"] = "x" * 9_000
        elif payload_padding:
            row["content"]["padding"] = "x" * payload_padding
        if row["entity"] == "middle" and row["content"]["span_id"] == "a":
            child = json.loads(json.dumps(row))
            child["source_record_id"] = f"db-{row['content']['trace_id']}"
            child["entity"] = "storage"
            child["content"].update(span_id="db", parent_span_id="a",
                                    parent_service="middle", span_name="sql")
            extra.append(child)
    if second_operation:
        for row in rows:
            copied = json.loads(json.dumps(row))
            copied["source_record_id"] = "refund-" + row["source_record_id"]
            copied["content"].pop("padding", None)
            copied["content"].update(trace_id="refund-" + row["content"]["trace_id"],
                                     span_name="refund")
            extra.append(copied)
    path.write_text("".join(json.dumps(row) + "\n" for row in [*rows, *extra]))
    assert reader.prepare_traces("c")["status"] == "ok"
    context = metric_context(reader)
    context = context.model_copy(update={"budget": context.budget.model_copy(
        update={"tool_record_limit": record_limit})})
    tools = ToolRegistry(context, reader, ledger=EvidenceLedger(), trace_pairs_v2=True)
    base = {"window_start": context.request.window_start.isoformat(),
            "window_end": context.request.window_end.isoformat()}
    return context, tools, base


def test_directional_query_distinguishes_upstream_effect_from_deeper_dependency(tmp_path):
    context, tools, base = three_service_chain(tmp_path)
    assert "query_trace_pairs" in {schema["function"]["name"] for schema in tools.schemas()}
    upstream = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle", "operation": "buy", "phase": "both"})
    downstream = tools.dispatch("query_trace_pairs", base | {
        "caller": "middle", "callee": "storage", "operation": "app-call", "phase": "both"})
    assert upstream.status == downstream.status == "ok"
    assert {record.entity for record in upstream.records} == {"edge", "middle"}
    assert {record.entity for record in downstream.records} == {"middle", "storage"}
    assert {record.content["phase"] for record in upstream.records} == {"normal", "abnormal"}
    assert {record.content["phase"] for record in downstream.records} == {"normal", "abnormal"}
    assert all(tools.dispatch("read_evidence", {"evidence_id": ref}).records == (record,)
               for result in (upstream, downstream)
               for ref, record in zip(result.evidence_ids, result.records))


@pytest.mark.parametrize("changes", [
    {"callee": "private"},
    {"caller": "private"},
    {"window_start": "2023-11-14T22:13:00Z"},
    {"window_end": "2023-11-14T22:16:00Z"},
    {"phase": "unknown"},
])
def test_directional_query_rejects_unauthorized_or_invalid_scope(tmp_path, changes):
    _, tools, base = three_service_chain(tmp_path)
    result = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle", "phase": "both"} | changes)
    assert result.status == "rejected" and not result.evidence_ids


def test_directional_query_filters_operation_and_phase(tmp_path):
    _, tools, base = three_service_chain(tmp_path)
    result = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle", "operation": "buy", "phase": "incident"})
    assert result.status == "ok"
    assert {record.content["phase"] for record in result.records} == {"abnormal"}
    missing = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle", "operation": "other", "phase": "both"})
    assert missing.status == "empty" and not missing.records


@pytest.mark.parametrize("limit,expected", [(3, 2), (4, 4), (5, 4)])
def test_directional_query_keeps_linked_pairs_together_at_record_limits(tmp_path, limit, expected):
    _, tools, base = three_service_chain(tmp_path, record_limit=limit, single_pair=True)
    result = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle", "operation": "buy"})
    assert result.status == "ok" and len(result.records) == expected
    assert len(result.evidence_ids) == expected
    assert {record.content["phase"] for record in result.records} == (
        {"normal"} if limit == 3 else {"normal", "abnormal"})
    assert result.truncated == (limit == 3)
    if limit == 3:
        assert result.error and "phase" in result.error
        continuation = tools.dispatch("query_trace_pairs", base | {
            "caller": "edge", "callee": "middle", "operation": "buy", "phase": "incident"})
        assert len(continuation.records) == 2 and not continuation.truncated


def test_oversized_span_does_not_leave_an_orphaned_pair(tmp_path):
    _, tools, base = three_service_chain(tmp_path, oversized=True, single_pair=True)
    result = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle", "operation": "buy"})
    assert result.truncated and result.error
    assert len(result.records) == 2
    assert {record.content["phase"] for record in result.records} == {"abnormal"}
    assert all(len(record.model_dump_json().encode("utf-8")) <= 8_192 for record in result.records)


def test_later_complete_operation_precedes_earlier_oversized_partial_group(tmp_path):
    _, tools, base = three_service_chain(tmp_path, oversized=True, single_pair=True,
                                         second_operation=True, record_limit=5)
    result = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle"})
    assert {record.content["span_name"] for record in result.records} == {"refund"}
    assert len(result.records) == 4 and result.truncated


def test_directional_query_timeout_returns_no_partial_witness(tmp_path):
    _, tools, base = three_service_chain(tmp_path, single_pair=True)
    ticks = iter((0, 4))
    tools._reader.clock = lambda: next(ticks)
    result = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle"})
    assert result.status == "timeout" and not result.records and not result.evidence_ids


def test_payload_byte_limit_keeps_pair_atomic_and_names_continuation(tmp_path):
    _, tools, base = three_service_chain(tmp_path, single_pair=True, payload_padding=6_500)
    result = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle", "operation": "buy"})
    assert len(result.records) == 2 and result.truncated
    assert result.error and "phase=incident" in result.error
    assert sum(len(record.model_dump_json().encode("utf-8")) + 1
               for record in result.records) <= 24_576


def test_indexed_group_matches_ordinary_source_records_and_visible_schema(tmp_path):
    context, tools, base = three_service_chain(tmp_path, single_pair=True)
    schema = next(item["function"] for item in tools.schemas()
                  if item["function"]["name"] == "query_trace_pairs")
    properties = schema["parameters"]["properties"]
    assert set(schema["parameters"]["required"]) == {
        "caller", "callee", "window_start", "window_end"}
    assert schema["parameters"]["additionalProperties"] is False
    assert set(properties["phase"]["enum"]) == {"both", "normal", "incident"}
    assert "partial" in schema["description"].lower()
    result = tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle", "operation": "buy"})
    ordinary = [tools._reader.read(context, "traces", service, result.query_window)
                for service in ("edge", "middle")]
    source_rows = {record.source_record_id: record for read in ordinary for record in read.records}
    assert result.source == ordinary[0].source
    assert all(source_rows[record.source_record_id] == record for record in result.records)
    assert result.coverage.window == ordinary[0].coverage.window
    assert all(tools.dispatch("read_evidence", {"evidence_id": ref}).records == (record,)
               for ref, record in zip(result.evidence_ids, result.records))
    assert tools.dispatch("query_trace_pairs", base | {
        "caller": "edge", "callee": "middle", "unexpected": True}).status == "rejected"
