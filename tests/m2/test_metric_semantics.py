import json

import pytest

from test_evidence_followup import trace_case
from sre_agent.domain.models import RunContext, RunInput, TimeWindow
from sre_agent.tools.metric_ranking import rank_metrics


def metric_context(reader):
    return RunContext(run_id="metrics", dataset_snapshot_id="c", software_version="test",
        allowed_services={"edge", "middle", "storage"}, request=RunInput(
            alert="errors", alert_service="edge", window_start=1700000000, window_end=1700000120))


def write_series(root, series):
    rows = []
    for service, signal, values, metadata in series:
        for index, (offset, value) in enumerate(values):
            rows.append({"source_record_id": f"{service}:{signal}:{len(rows)}", "entity": service,
                         "event_time": 1700000000 + offset, "original_location": "metrics.jsonl",
                         "content": {"signal": signal, "value": value, **metadata}})
    (root / "c/metrics.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_counter_ranking_compares_rates_instead_of_accumulation(tmp_path):
    reader = trace_case(tmp_path, 90)
    write_series(tmp_path, [
        ("edge", "requests", [(0, 10), (20, 30), (40, 50), (60, 70), (80, 90), (100, 110)],
         {"metric_type": "counter", "unit": "requests"}),
        ("middle", "requests", [(0, 100), (20, 120), (40, 140), (60, 160), (80, 360), (100, 560)],
         {"metric_type": "counter", "unit": "requests"}),
    ])
    result = rank_metrics(reader, metric_context(reader))
    assert result.records[0].entity == "middle"
    content = result.records[0].content
    assert content["before"] == 1 and content["after"] == 10
    assert content["calculation"] == "counter_rate"
    assert content["unit"] == "requests/s"
    assert content["source_record_ids"]


def test_counter_reset_and_irregular_sampling_are_explicit(tmp_path):
    reader = trace_case(tmp_path, 90)
    write_series(tmp_path, [("edge", "requests", [(0, 10), (10, 20), (40, 50),
                           (60, 100), (70, 5), (100, 65)], {"metric_type": "counter"})])
    result = rank_metrics(reader, metric_context(reader), service_filter="edge")
    content = result.records[0].content
    assert content["before"] == 1 and content["after"] == 2
    assert content["counter_resets"] == 1
    assert content["dropped_intervals"] == 1


def test_histogram_mean_and_dimensions_remain_distinct(tmp_path):
    reader = trace_case(tmp_path, 90)
    rows = []
    for route, totals in (("a", (10, 100)), ("b", (20, 20))):
        for offset, total in zip((10, 70), totals):
            rows.append({"source_record_id": f"{route}:{offset}", "entity": "edge",
                "event_time": 1700000000 + offset, "original_location": "metrics.jsonl",
                "content": {"signal": "duration", "aggregation": "histogram", "count": 10,
                            "sum": total, "unit": "s", "dimensions": {"route": route}}})
    (tmp_path / "c/metrics.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = rank_metrics(reader, metric_context(reader), service_filter="edge")
    assert len(result.records) == 2
    details = {r.content["dimensions"]["route"]: r.content for r in result.records}
    assert details["a"]["before"] == 1 and details["a"]["after"] == 10
    assert details["b"]["change_status"] == "unchanged"
    assert details["a"]["calculation"] == "histogram_mean"
    assert "quantile" not in details["a"]


def test_unknown_sum_and_incomplete_counter_are_marked(tmp_path):
    reader = trace_case(tmp_path, 90)
    write_series(tmp_path, [
        ("edge", "sum", [(10, 1), (70, 100)], {"aggregation": "metrics_sum"}),
        ("edge", "sparse", [(10, 1), (70, 100)], {"metric_type": "counter"}),
    ])
    result = rank_metrics(reader, metric_context(reader), service_filter="edge")
    details = {r.content["signal"]: r.content for r in result.records}
    assert details["sum"]["semantic_status"] == "unknown_temporality"
    assert details["sparse"]["change_status"] == "insufficient_samples"
    assert details["sparse"]["relative_change"] is None


def test_export_preserves_source_metric_semantics_and_dimensions(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from sre_agent.evaluation.ops_lite import export_case

    source = tmp_path / "raw"
    source.mkdir()
    (source / "label.json").write_text(json.dumps({"faults": [], "service_edges": [],
                                                   "process_applicable": False}))
    pq.write_table(pa.table({
        "time": pa.array([1700000000000000000], type=pa.timestamp("ns", tz="UTC")),
        "service_name": ["edge"], "metric": ["requests"], "value": [10.0],
        "metric_type": ["counter"], "unit": ["requests"], "attr.route": ["/buy"],
    }), source / "normal_metrics_sum.parquet")
    export_case(source, tmp_path / "bundle", "external-001")
    row = json.loads((tmp_path / "bundle/observations/external-001/metrics.jsonl").read_text())
    assert row["content"]["metric_type"] == "counter"
    assert row["content"]["unit"] == "requests"
    assert row["content"]["dimensions"] == {"attr.route": "/buy"}


def test_metric_queries_can_select_a_specific_dimension(tmp_path):
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry

    reader = trace_case(tmp_path, 90)
    write_series(tmp_path, [("middle", "requests", [(10, 10), (70, 100)],
                           {"dimensions": {"route": "a"}}),
                          ("middle", "requests", [(10, 20), (70, 20)],
                           {"dimensions": {"route": "b"}})])
    tools = ToolRegistry(metric_context(reader), reader, ledger=EvidenceLedger())
    result = tools.dispatch("query_metrics", {
        "service": "middle", "signal": "requests", "dimensions": {"route": "a"},
        "window_start": 1700000060, "window_end": 1700000120,
    })
    assert result.status == "ok" and len(result.records) == 1
    assert result.records[0].content["dimensions"] == {"route": "a"}


def test_declared_delta_counters_use_their_own_intervals(tmp_path):
    reader = trace_case(tmp_path, 90)
    write_series(tmp_path, [("edge", "requests", [(10, 10), (30, 20), (70, 100), (90, 200)],
                           {"metric_type": "counter", "temporality": "delta", "interval_seconds": 10})])
    content = rank_metrics(reader, metric_context(reader), service_filter="edge").records[0].content
    assert content["before"] == 1.5 and content["after"] == 15
    assert content["calculation"] == "delta_rate"


def test_prepared_metric_groups_serve_scoped_details_without_rescanning(tmp_path):
    reader = trace_case(tmp_path, 90)
    context = metric_context(reader)
    prepared = rank_metrics(reader, context, prepare=True)
    assert prepared.status == "ok"
    ticks = iter(range(100))
    reader.clock = lambda: next(ticks) * 10
    assert rank_metrics(reader, context, service_filter="middle").records[0].entity == "middle"
    # An input change must invalidate the prepared groups.
    (tmp_path / "c/metrics.jsonl").write_text("")
    assert not rank_metrics(reader, context).records


def test_prepared_metric_query_reads_exact_records_without_a_full_scan(tmp_path):
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry
    reader = trace_case(tmp_path, 90)
    path = tmp_path / "c/metrics.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    noise = [dict(rows[0], source_record_id=f"noise-{n}", entity="outside") for n in range(100)]
    path.write_text("".join(json.dumps(row) + "\n" for row in [*noise, *rows]))
    context = metric_context(reader)
    rank_metrics(reader, context, prepare=True)
    ticks = iter(range(200))
    reader.clock = lambda: next(ticks) / 10
    tools = ToolRegistry(context, reader, ledger=EvidenceLedger())
    result = tools.dispatch("query_metrics", {"service": "middle", "signal": "latency-90",
        "window_start": 1700000060, "window_end": 1700000120})
    assert result.status == "ok" and result.coverage.observed == 1
    from sre_agent.domain.models import SourceRecord
    assert result.records[0] == SourceRecord.model_validate(next(
        row for row in rows if row["entity"] == "middle" and row["content"]["value"] == 8))


def test_prepared_short_window_does_not_hide_records_in_a_wider_query(tmp_path):
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry
    reader = trace_case(tmp_path, 90)
    context = metric_context(reader)
    short_request = context.request.model_copy(update={"window_end": TimeWindow(
        start=1700000000, end=1700000060).end})
    rank_metrics(reader, context.model_copy(update={"request": short_request}), prepare=True)
    result = ToolRegistry(context, reader, ledger=EvidenceLedger()).dispatch("query_metrics", {
        "service": "middle", "signal": "latency-90", "window_start": 1700000060, "window_end": 1700000120})
    assert result.status == "ok" and result.records[0].content["value"] == 8
