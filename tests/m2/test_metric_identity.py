import json

import pytest

from sre_agent.agent.budget import RunBudget
from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.runner import InvestigationRunner
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.domain.models import RunContext, RunInput
from sre_agent.domain.ports import ToolAction
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.metric_ranking import rank_metrics
from sre_agent.tools.registry import ToolRegistry

from test_evidence_followup import trace_case
from test_metric_semantics import write_series


def _runner(tmp_path, *, metric_service="edge", reverse_rows=False):
    reader = trace_case(tmp_path, 90)
    write_series(tmp_path, [
        (metric_service, "latency", [(10, 10), (70, 100)], {"dimensions": {"route": "a"}}),
        (metric_service, "latency", [(10, 10), (70, 50)], {"dimensions": {"route": "b"}}),
    ])
    if reverse_rows:
        path = tmp_path / "c/metrics.jsonl"
        path.write_text("".join(line + "\n" for line in reversed(path.read_text().splitlines())))
    context = RunContext(
        run_id="dimension-regression", dataset_snapshot_id="c", software_version="test",
        allowed_services={"edge", "middle", "storage"},
        request=RunInput(alert="slow", alert_service="edge",
                         window_start=1700000000, window_end=1700000120),
    )
    ledger = EvidenceLedger()
    tools = ToolRegistry(context, reader, ledger=ledger, ranked=True, followup=True,
                         semantic_metrics=True)
    runner = InvestigationRunner(context, tools, ScriptedModel([]), ReportPublisher(ledger))
    runner.budget = RunBudget(context.budget)
    return reader, context, tools, runner


def test_same_metric_other_dimension_is_queried_with_its_filter(tmp_path):
    reader, context, tools, runner = _runner(tmp_path)
    rank = rank_metrics(reader, context)
    assert rank.records[0].content["dimensions"] == {"route": "a"}
    midpoint = context.request.window_start + (context.request.window_end - context.request.window_start) / 2

    runner._check_secondary_metric(rank.records[0], midpoint)

    queries = [event for event in runner.events if event.next_check and
               event.next_check.name == "query_metrics"]
    assert len(queries) == 1
    assert queries[0].next_check.arguments["dimensions"] == {"route": "b"}
    assert queries[0].result.status == "ok"
    assert {record.content["dimensions"]["route"] for record in queries[0].result.records} == {"b"}
    assert all(tools.dispatch("read_evidence", {"evidence_id": ref}).records[0].content["dimensions"] ==
               {"route": "b"} for ref in queries[0].result.evidence_ids)


@pytest.mark.parametrize("service", ["edge", "middle"])
@pytest.mark.parametrize("reverse_rows", [False, True])
def test_metric_identity_survives_service_choice_and_record_order(tmp_path, service, reverse_rows):
    reader, context, _, runner = _runner(tmp_path, metric_service=service, reverse_rows=reverse_rows)
    ranking = rank_metrics(reader, context)
    assert ranking.records[0].entity == service
    assert ranking.records[0].content["dimensions"] == {"route": "a"}
    midpoint = context.request.window_start + (context.request.window_end - context.request.window_start) / 2
    runner._check_secondary_metric(ranking.records[0], midpoint)
    query = next(event for event in runner.events if event.next_check
                 and event.next_check.name == "query_metrics")
    assert query.next_check.arguments["service"] == service
    assert query.next_check.arguments["dimensions"] == {"route": "b"}
    assert {record.content["dimensions"]["route"] for record in query.result.records} == {"b"}


def test_checked_queries_keep_distinct_dimensions(tmp_path):
    _, context, _, runner = _runner(tmp_path)
    for route in ("a", "b"):
        runner._collect(ToolAction(name="query_metrics", arguments={
            "service": "edge", "signal": "latency", "dimensions": {"route": route},
            "window_start": context.request.window_start.isoformat(),
            "window_end": context.request.window_end.isoformat(),
        }), "compare routes")

    history = runner._checked_queries()
    assert len(history) == 2
    assert {json.dumps(item["arguments"]["dimensions"], sort_keys=True) for item in history} == {
        '{"route": "a"}', '{"route": "b"}',
    }


def test_checked_queries_normalize_equivalent_utc_windows(tmp_path):
    _, context, _, runner = _runner(tmp_path)
    for start, end in (("2023-11-14T22:13:20Z", "2023-11-14T22:15:20Z"),
                       ("2023-11-14T22:13:20+00:00", "2023-11-14T22:15:20+00:00")):
        runner._collect(ToolAction(name="query_metrics", arguments={
            "service": "edge", "signal": "latency", "dimensions": {"route": "a"},
            "window_start": start, "window_end": end,
        }), "compare route")

    history = runner._checked_queries()
    assert len(history) == 1
    assert history[0]["count"] == 2


def test_checked_queries_do_not_merge_filters_that_differ_after_display_limit(tmp_path):
    _, context, _, runner = _runner(tmp_path)
    from sre_agent.agent.runner import InvestigationEvent, Phase
    from sre_agent.domain.models import ToolResult

    for suffix in ("left", "right"):
        runner.events.append(InvestigationEvent(Phase.COLLECT, "check",
            next_check=ToolAction(name="get_db_diagnostics", arguments={
                "service": "edge", "query_id": "x" * 100 + suffix,
                "window_start": context.request.window_start.isoformat(),
                "window_end": context.request.window_end.isoformat(),
            }), result=ToolResult(status="empty", source="snapshot:c:diagnostics")))
    history = runner._checked_queries()
    assert len(history) == 2
    assert history[0]["arguments"]["query_id"] != history[1]["arguments"]["query_id"]


def test_followup_preserves_ranked_metric_dimensions(tmp_path):
    _, context, _, runner = _runner(tmp_path)
    from sre_agent.domain.models import SourceRecord, TimeWindow

    window = TimeWindow(start=context.request.window_start, end=context.request.window_end)
    records = [SourceRecord(source_record_id=f"r-{service}", entity=service, validity=window,
                            original_location="metrics.jsonl", content={
                                "signal": "latency", "dimensions": {"route": route}})
               for service, route in (("edge", "a"), ("middle", "a"), ("storage", "b"))]
    midpoint = context.request.window_start + (context.request.window_end - context.request.window_start) / 2

    runner._follow_ranked_latency(records, midpoint)

    queries = [event for event in runner.events if event.next_check and
               event.next_check.name == "query_metrics"]
    assert len(queries) == 1
    chosen = queries[0].next_check.arguments["service"]
    expected = next(record.content["dimensions"] for record in records if record.entity == chosen)
    assert queries[0].next_check.arguments["dimensions"] == expected


def test_partial_dimension_query_matches_before_and_after_prepared_index_with_scoped_readback(tmp_path):
    from sre_agent.domain.models import RunInput

    reader, context, tools, _ = _runner(tmp_path)
    write_series(tmp_path, [
        ("edge", "latency", [(10, 10), (70, 100)],
         {"dimensions": {"route": "a", "pod": "one"}}),
        ("edge", "latency", [(10, 10), (70, 50)],
         {"dimensions": {"route": "b", "pod": "two"}}),
    ])
    arguments = {"service": "edge", "signal": "latency", "dimensions": {"route": "a"},
        "window_start": context.request.window_start.isoformat(),
        "window_end": context.request.window_end.isoformat()}
    ordinary = tools.dispatch("query_metrics", arguments)
    assert ordinary.status == "ok" and ordinary.evidence_ids
    assert {tuple(sorted(record.content["dimensions"].items())) for record in ordinary.records} == {
        (("pod", "one"), ("route", "a"))}

    prepared = rank_metrics(reader, context, prepare=True)
    assert prepared.status == "ok"
    indexed = tools.dispatch("query_metrics", arguments)
    assert indexed.status == "ok"
    assert indexed.evidence_ids == ordinary.evidence_ids
    assert indexed.records == ordinary.records
    assert all(tools.dispatch("read_evidence", {"evidence_id": ref}).records[0] == record
               for ref, record in zip(indexed.evidence_ids, indexed.records))

    restricted = context.model_copy(update={"allowed_services": frozenset({"middle"}),
        "request": RunInput(alert="slow", alert_service="middle",
            window_start=context.request.window_start, window_end=context.request.window_end)})
    restricted_tools = ToolRegistry(restricted, reader, ledger=tools._ledger)
    assert restricted_tools.dispatch("query_metrics", arguments).status == "rejected"
    assert restricted_tools.dispatch("read_evidence", {
        "evidence_id": ordinary.evidence_ids[0]}).status == "rejected"
