import json
from importlib.util import find_spec

import pytest

from sre_agent.domain.models import BudgetConfig, RunContext, RunInput, TimeWindow


START = "2026-12-01T04:00:00Z"
END = "2026-12-01T04:10:00Z"


def test_snapshot_adapter_is_discoverable():
    assert find_spec("sre_agent.tools") is not None, "snapshot adapter is missing"


@pytest.fixture
def snapshot(tmp_path):
    from sre_agent.tools.snapshots import SnapshotReader

    source = tmp_path / "dev-001"
    source.mkdir()
    (tmp_path / "manifest.json").write_text(json.dumps({
        "cases": [{
            "case_id": "dev-001", "window": {"start": START, "end": END},
            "modalities": {"metrics": "available", "logs": "available", "diagnostics": "available"},
            "truncated_modalities": [],
        }],
    }), encoding="utf-8")
    return SnapshotReader(tmp_path), source


def context():
    return RunContext(
        run_id="run-1", dataset_snapshot_id="dev-001", software_version="demo",
        allowed_services=["checkout", "database"],
        request=RunInput(alert_service="checkout", alert="pool alert", window_start=START, window_end=END),
        budget=BudgetConfig(tool_record_limit=1),
    )


def window():
    return TimeWindow(start=START, end=END)


def record(identifier, entity="database", **time):
    return {"source_record_id": identifier, "entity": entity,
            "content": {"signal": "pool_in_use"}, "original_location": f"test:{identifier}", **time}


def write_records(source, modality, *records):
    (source / f"{modality}.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in records), encoding="utf-8",
    )


def test_metric_records_are_scoped_before_truncation(snapshot):
    reader, source = snapshot
    write_records(source, "metrics",
                  record("private", "private", event_time=START),
                  record("first", event_time=START),
                  record("second", event_time="2026-12-01T04:01:00Z"),
                  record("end", event_time=END))
    result = reader.read(context(), "metrics", "database", window())
    assert result.status == "ok"
    assert result.records[0].source_record_id == "first"
    assert result.records[0].original_location == "test:first"
    assert result.truncated
    assert result.coverage.observed == 2
    assert result.coverage.window == window()
    assert result.query_window == window()


def test_diagnostic_validity_overlaps_but_does_not_include_touching_boundary(snapshot):
    reader, source = snapshot
    write_records(source, "diagnostics",
                  record("touching", validity={"start": "2026-12-01T03:59:00Z", "end": START}),
                  record("overlap", validity={"start": "2026-12-01T03:59:59Z", "end": END}))
    result = reader.read(context(), "diagnostics", "database", window())
    assert result.status == "ok"
    assert [item.source_record_id for item in result.records] == ["overlap"]
    assert not result.truncated


def test_empty_source_and_missing_modality_are_distinct(snapshot):
    reader, source = snapshot
    write_records(source, "logs")
    result = reader.read(context(), "logs", "database", window())
    assert result.status == "empty"
    assert result.coverage.observed == 0
    assert result.coverage.window == window()
    result = reader.read(context(), "traces", "database", window())
    assert result.status == "unavailable"
    assert result.coverage is None


def test_corrupt_source_returns_error_without_partial_records(snapshot):
    reader, source = snapshot
    write_records(source, "logs", record("first", event_time=START))
    with (source / "logs.jsonl").open("a", encoding="utf-8") as stream:
        stream.write("broken json\n")
    result = reader.read(context(), "logs", "database", window())
    assert result.status == "error"
    assert not result.records


def test_adapter_does_not_read_an_unauthorized_source(snapshot):
    reader, _ = snapshot
    result = reader.read(context(), "metrics", "private", window())
    assert result.status == "rejected"
    assert not result.records


def test_adapter_reports_timeout_without_returning_partial_results(snapshot):
    reader, source = snapshot
    write_records(source, "logs", record("first", event_time=START))
    times = iter([0, 1, 4])
    reader.clock = lambda: next(times)
    result = reader.read(context(), "logs", "database", window())
    assert result.status == "timeout"
    assert not result.records
