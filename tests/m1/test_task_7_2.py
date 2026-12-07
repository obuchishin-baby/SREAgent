import json
from importlib.util import find_spec

from sre_agent.domain.models import RunContext, RunInput, TimeWindow
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry
from sre_agent.tools.snapshots import SnapshotReader


START = "2024-01-15T20:00:00Z"
END = "2024-01-15T20:02:00Z"
EPOCH = 1705348800


def test_public_adapter_is_available():
    assert find_spec("sre_agent.tools.public_data") is not None, "public telemetry adapter not implemented"


def test_anonymous_export_and_registry_keep_provenance_and_authorization(tmp_path):
    from sre_agent.tools.public_data import export_case

    raw = tmp_path / "re2ob_checkoutservice_cpu_1"
    raw.mkdir()
    observations = tmp_path / "observations"
    tables = {
        "metrics.parquet": [{"time": EPOCH, "checkoutservice_cpu": 3, "currencyservice_cpu": 5,
                             "private_cpu": 6, "checkoutservice_mem": float("nan")}],
        "logs.parquet": [{"timestamp": EPOCH + 1, "container_name": "checkoutservice",
                          "message": "request failed password=secret123"}],
        "traces.parquet": [
            {"startTimeMillis": EPOCH * 1000, "traceID": "0001", "spanID": "000a", "parentSpanID": "",
             "serviceName": "checkoutservice", "duration": 20, "statusCode": 0},
            {"startTimeMillis": EPOCH * 1000 + 1, "traceID": "0001", "spanID": "000b",
             "parentSpanID": "000a", "serviceName": "currencyservice", "duration": 5, "statusCode": 0},
        ],
    }
    read_paths = []
    for name in tables:
        (raw / name).touch()
    (raw / "inject_time.txt").write_text("must not be read", encoding="utf-8")

    def rows(path):
        read_paths.append(path.name)
        assert path.name in tables
        return iter(tables[path.name])

    export_case(raw, observations, "public-dev-001", TimeWindow(start=START, end=END),
                ("checkoutservice", "currencyservice"), rows=rows)
    assert set(read_paths) == set(tables)
    all_observations = "".join(path.read_text(encoding="utf-8") for path in observations.rglob("*.json*"))
    assert not any(value in all_observations for value in ("secret123", raw.name, "inject_time", "private"))

    reader = SnapshotReader(observations)
    def registry(services, *, ledger=None):
        context = RunContext(
            run_id="test", dataset_snapshot_id="public-dev-001", allowed_services=services,
            software_version="test", request=RunInput(alert_service="currencyservice", alert="error",
                                                      window_start=START, window_end=END),
        )
        return ToolRegistry(context, reader, ledger=ledger or EvidenceLedger())

    ledger = EvidenceLedger()
    tools = registry(("checkoutservice", "currencyservice"), ledger=ledger)
    query = {"service": "currencyservice", "window_start": START, "window_end": END}
    assert tools.dispatch("get_topology", query).status == "unavailable"
    assert tools.dispatch("get_db_diagnostics", query).status == "unavailable"
    assert tools.dispatch("query_traces", query | {"service": "private"}).status == "rejected"
    result = tools.dispatch("query_traces", query | {"trace_id": "0001"})
    assert result.status == "ok" and result.evidence_ids
    assert result.records[0].original_location == "traces.parquet#row=1"
    assert result.records[0].content["parent_service"] == "checkoutservice"
    assert result.records[0].content["span_id"] == "000b"
    assert result.records[0].event_time.microsecond == 1000
    isolated = registry(("currencyservice",)).dispatch("query_traces", query)
    assert isolated.records[0].content["parent_redacted"] is True
    assert "checkoutservice" not in isolated.model_dump_json()
    reread = registry(("currencyservice",), ledger=ledger).dispatch(
        "read_evidence", {"evidence_id": result.evidence_ids[0]},
    )
    assert reread.records[0].content["parent_redacted"] is True
    assert "checkoutservice" not in reread.model_dump_json()
    metrics = tools.dispatch("query_metrics", query | {"signal": "cpu"})
    assert metrics.records[0].content["value"] == 5
    assert metrics.records[0].original_location.endswith("column=currencyservice_cpu")
    assert reader.cases["public-dev-001"]["modalities"]["topology"] == "unavailable"
