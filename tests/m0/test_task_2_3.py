from importlib.util import find_spec
from unittest.mock import Mock

import pytest

from sre_agent.domain.models import RunContext, RunInput, SourceRecord, TimeWindow, ToolResult
from sre_agent.tools.registry import ToolRegistry


START = "2026-12-01T04:00:00Z"
END = "2026-12-01T04:10:00Z"


def context(run_id="run-1", services=("checkout", "database")):
    return RunContext(
        run_id=run_id, dataset_snapshot_id="dev-001", software_version="test", allowed_services=services,
        request=RunInput(alert_service="checkout", alert="pool alert", window_start=START, window_end=END),
    )


def test_evidence_ledger_is_discoverable():
    assert find_spec("sre_agent.storage") is not None, "evidence ledger is missing"


@pytest.fixture
def evidence_setup():
    from sre_agent.storage.evidence import EvidenceLedger

    ledger = EvidenceLedger()
    adapter = Mock()
    adapter.read.return_value = ToolResult(
        status="ok", source="snapshot:dev-001:logs", query_window=TimeWindow(start=START, end=END),
        records=[SourceRecord(
            source_record_id="row-5", entity="database", event_time=START,
            content={"event": "checkout"}, original_location="fixture:5",
        )],
    )
    return ledger, adapter


def test_supported_tool_records_receive_stable_traceable_ids_and_reread_costs_attempt(evidence_setup):
    ledger, adapter = evidence_setup
    registry = ToolRegistry(context(), adapter, ledger=ledger)
    parameters = {"service": "database", "window_start": START, "window_end": END}
    first = registry.dispatch("search_logs", parameters)
    second = registry.dispatch("search_logs", parameters)
    assert first.evidence_ids == second.evidence_ids
    evidence_id, = first.evidence_ids
    assert evidence_id.startswith("ev-") and evidence_id != "row-5"
    evidence = ledger.read(context(), evidence_id)
    assert evidence.original_location == "fixture:5"
    assert evidence.source_record_id == "row-5"
    assert evidence.run_id == "run-1"
    rerun = registry.dispatch("read_evidence", {"evidence_id": evidence_id})
    assert rerun.evidence_ids == (evidence_id,)
    assert rerun.records[0].content == {"event": "checkout"}
    assert registry.attempts == 3
    assert adapter.read.call_count == 2


def test_unknown_cross_run_and_unauthorized_evidence_is_not_disclosed(evidence_setup):
    ledger, adapter = evidence_setup
    evidence_id, = ledger.add_result(context(), adapter.read.return_value)
    for run, reference in [
        (context("run-2"), evidence_id),
        (context(services=("checkout",)), evidence_id),
        (context(), "ev-missing"),
        (context(), "kb-pool"),
    ]:
        registry = ToolRegistry(run, adapter, ledger=ledger)
        result = registry.dispatch("read_evidence", {"evidence_id": reference})
        assert result.status == "rejected"
        assert not result.records
        assert registry.attempts == 1
    adapter.read.assert_not_called()


def test_error_events_and_out_of_scope_records_do_not_create_evidence(evidence_setup):
    ledger, adapter = evidence_setup
    result = adapter.read.return_value
    assert ledger.add_result(context(), result.model_copy(update={"status": "error"})) == ()
    assert ledger.add_result(context(services=("checkout",)), result) == ()
