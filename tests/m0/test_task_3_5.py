import json
import runpy
from pathlib import Path

import pytest

from sre_agent.domain.models import Candidate, RunContext, SourceRecord, TimeWindow
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.snapshots import SnapshotReader


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def snapshots(tmp_path):
    generator = runpy.run_path(str(ROOT / "scripts" / "build_dev_snapshots.py"))
    definitions = json.loads((ROOT / "data" / "dev" / "manifest.json").read_text(encoding="utf-8"))
    output = tmp_path / "snapshots"
    generator["build"](output, definitions)
    return SnapshotReader(output / "observations"), generator


def collect(snapshots, case_id, *, change=None):
    reader, generator = snapshots
    window = TimeWindow(start=generator["START"], end=generator["END"])
    context = RunContext(
        run_id=case_id, dataset_snapshot_id=case_id, allowed_services={"checkout", "database"},
        software_version="test",
        request={"alert_service": "checkout", "alert": "Checkout latency",
                 "window_start": window.start, "window_end": window.end},
    )
    ledger = EvidenceLedger()
    results = []
    for modality in ("metrics", "logs", "diagnostics"):
        result = reader.read(context, modality, "database", window)
        if change:
            result = change(modality, result, generator)
        results.append(result.model_copy(update={"evidence_ids": ledger.add_result(context, result)}))
    ids = {
        row.source_record_id: identifier
        for result in results
        for row, identifier in zip(result.records, result.evidence_ids)
    }
    return context, ledger, tuple(results), ids


def candidate(mechanism, ids, *, status="supported", entity="database"):
    return Candidate(
        root_cause_entity=entity, mechanism=mechanism,
        granularity="mechanism" if mechanism else "entity",
        status=status, supporting_evidence_ids=tuple(ids),
    )


def publisher(ledger):
    from sre_agent.agent.report import ReportPublisher

    return ReportPublisher(ledger)


@pytest.mark.parametrize(("case_id", "mechanism", "status"), [
    ("dev-001", "missing_index", "supported"),
    ("dev-002", "unreturned_connections", "supported"),
    ("dev-003", "missing_index", "insufficient_evidence"),
    ("l0-002", "missing_index", "supported"),
    ("l0-003", "missing_index", "insufficient_evidence"),
    ("l0-004", "unreturned_connections", "insufficient_evidence"),
    ("l0-006", "missing_index", "insufficient_evidence"),
    ("l0-007", "missing_index", "insufficient_evidence"),
    ("l0-008", "unreturned_connections", "insufficient_evidence"),
    ("l0-009", "unreturned_connections", "insufficient_evidence"),
    ("l0-010", "unreturned_connections", "supported"),
    ("l0-011", "unreturned_connections", "insufficient_evidence"),
    ("l0-012", "missing_index", "supported"),
])
def test_generated_cases(snapshots, case_id, mechanism, status):
    context, ledger, results, ids = collect(snapshots, case_id)
    publish = publisher(ledger)
    report = publish(context, (candidate(mechanism, ids.values()),), results, "model_finished")
    assert report.status == status
    assert report.findings[0].status == status
    assert report.checked_services == ("database",)
    assert report.stop_reason == "model_finished"
    check, = publish.last_validation
    assert check.hard.passed
    assert check.mechanism.passed == (status == "supported")
    if status == "insufficient_evidence":
        assert report.unresolved_issues and report.follow_up


@pytest.mark.parametrize("reference", ["unknown", "foreign", "unauthorized", "outside_window", "other_snapshot"])
def test_hard_reference_failures(snapshots, reference):
    context, ledger, results, ids = collect(snapshots, "dev-001")
    ref = ids["m1"]
    if reference == "unknown":
        ref = "ev-invented"
    elif reference == "foreign":
        other = context.model_copy(update={"run_id": "other-run"})
        ref, = ledger.add_result(other, results[0].model_copy(update={"records": (results[0].records[-1],)}))
    elif reference == "unauthorized":
        context = context.model_copy(update={"allowed_services": frozenset({"checkout"})})
    elif reference == "outside_window":
        context = context.model_copy(update={"request": context.request.model_copy(
            update={"window_end": results[0].records[0].event_time},
        )})
    else:
        context = context.model_copy(update={"dataset_snapshot_id": "another-snapshot"})
    raw = candidate("missing_index", ()).model_copy(update={"counter_evidence_ids": (ref,)})
    publish = publisher(ledger)
    report = publish(context, (raw,), results, "budget_exhausted")
    check, = publish.last_validation
    assert not check.hard.passed and ref in " ".join(check.hard.reasons)
    assert check.semantic.passed is None and check.mechanism.passed is None
    assert report.status == "insufficient_evidence"
    assert report.findings[0].counter_evidence_ids == ()
    assert publish.raw_candidates == (raw,)
    assert publish.last_report == report


def test_real_symptom_citation_fails_semantics(snapshots):
    context, ledger, results, ids = collect(snapshots, "dev-001")
    publish = publisher(ledger)
    report = publish(context, (candidate("missing_index", (ids["m1"],)),), results, "done")
    check, = publish.last_validation
    assert check.hard.passed and not check.semantic.passed and not check.mechanism.passed
    assert report.findings[0].supporting_evidence_ids == (ids["m1"],)
    assert report.status == "insufficient_evidence"


def test_entity_can_be_supported_with_mechanism_unknown(snapshots):
    context, ledger, results, ids = collect(snapshots, "dev-001")
    publish = publisher(ledger)
    citations = [ids[key] for key in ("m1", "m2", "d3")]
    report = publish(context, (candidate(None, citations),), results, "done")
    finding, = report.findings
    assert finding.status == "supported" and finding.granularity == "entity"
    assert finding.mechanism is None and report.follow_up
    check, = publish.last_validation
    assert check.semantic.passed and check.mechanism.passed is None
    assert publish(context, (candidate(None, (ids["m1"],)),), results, "done").status == "insufficient_evidence"


def test_runner_history_only_publishes_last_candidate(snapshots):
    context, ledger, results, ids = collect(snapshots, "dev-001")
    history = (candidate("missing_index", ids.values()), candidate(None, (), status="insufficient_evidence"))
    publish = publisher(ledger)
    report = publish(context, history, results, "done")
    assert publish.raw_candidates == history
    finding, = report.findings
    assert finding.rank == 1 and report.status == "insufficient_evidence"
    assert len(publish.last_validation) == 1
    assert publish(context, (), results, "deadline").findings == ()
    assert publish.raw_candidates == publish.last_validation == ()


def test_uncited_return_blocks_confirmation(snapshots):
    context, ledger, results, ids = collect(snapshots, "l0-004")
    publish = publisher(ledger)
    raw = candidate("unreturned_connections", [ids[key] for key in ("m1", "l1", "l2", "d1")])
    finding, = publish(context, (raw,), results, "done").findings
    check, = publish.last_validation
    assert check.hard.passed and not check.semantic.passed
    assert finding.status == "insufficient_evidence"
    assert finding.counter_evidence_ids == (ids["l9"],)


@pytest.mark.parametrize("conflict", [False, True])
def test_independent_parallel_causes_and_scoped_conflict(snapshots, conflict):
    def supplement(modality, result, generator):
        extra = []
        if modality in ("logs", "diagnostics"):
            for row in generator["fixture"]("lifecycle")[modality]:
                extra.append({**row, "source_record_id": "life-" + row["source_record_id"]})
        if conflict and modality == "diagnostics":
            metadata = generator["fixture"]("index")["diagnostics"][1]
            extra.append({**metadata, "source_record_id": "conflict",
                          "content": {**metadata["content"], "matching_index": True}})
        return result.model_copy(update={
            "records": result.records + tuple(SourceRecord.model_validate(row) for row in extra),
        })

    context, ledger, results, ids = collect(snapshots, "dev-001", change=supplement)
    index = candidate("missing_index", [ids[key] for key in ("m1", "m2", "d1", "d2", "d3")])
    lifecycle = candidate("unreturned_connections", [ids[key] for key in ("m1", "life-l1", "life-l2", "life-d1")])
    publish = publisher(ledger)
    report = publish.publish_findings(context, (index, lifecycle), results, "done")
    assert publish.publish_findings(context, (index, lifecycle), tuple(reversed(results)), "done") == report
    assert report.status == "supported"
    first, second = report.findings
    assert (first.rank, second.rank) == (1, 2)
    assert second.status == "supported"
    assert first.status == ("insufficient_evidence" if conflict else "supported")
    if conflict:
        assert first.counter_evidence_ids == (ids["conflict"],)
        assert second.counter_evidence_ids == ()
        assert report.follow_up
    else:
        assert all("Concurrent" in finding.rationale for finding in report.findings)


@pytest.mark.parametrize(("case_id", "modality", "row_id", "update"), [
    ("dev-001", "metrics", "m2", {"event_time": "2026-12-01T04:01:09Z"}),
    ("dev-001", "diagnostics", "d3", {"query_id": "unrelated"}),
    ("dev-001", "logs", "l1", {"connection_id": "unrelated"}),
    ("dev-001", "diagnostics", "d2", {"table": "unrelated"}),
    ("dev-002", "diagnostics", "d1", {"connection_id": "unrelated"}),
    ("dev-002", "diagnostics", "d1", {"lifecycle_events_complete": False}),
])
def test_local_rule_requires_linkage_order_and_coverage(snapshots, case_id, modality, row_id, update):
    def change(source, result, _):
        if source != modality:
            return result
        records = [
            SourceRecord.model_validate({
                **row.model_dump(), **(update if "event_time" in update
                                      else {"content": {**row.content, **update}}),
            }) if row.source_record_id == row_id else row
            for row in result.records
        ]
        return result.model_copy(update={"records": tuple(records)})

    context, ledger, results, ids = collect(snapshots, case_id, change=change)
    mechanism = "missing_index" if case_id == "dev-001" else "unreturned_connections"
    publish = publisher(ledger)
    assert publish(context, (candidate(mechanism, ids.values()),), results, "done").status == "insufficient_evidence"
    check, = publish.last_validation
    assert check.hard.passed and not check.mechanism.passed


def test_foreign_snapshot_namespace_cannot_authorize_a_reference(snapshots):
    context, ledger, results, ids = collect(snapshots, "dev-001")
    result = results[0].model_copy(update={
        "source": "snapshot:dev-001:foreign:metrics",
        "records": (results[0].records[-1],),
    })
    identifier, = ledger.add_result(context, result)
    publish = publisher(ledger)
    publish(context, (candidate(None, (ids["m2"], identifier)),), results, "done")
    check, = publish.last_validation
    assert not check.hard.passed and check.semantic.passed is None


def test_return_in_tool_result_with_incomplete_coverage_still_blocks_confirmation(snapshots):
    def change(modality, result, _):
        if modality != "logs":
            return result
        return result.model_copy(update={"coverage": result.coverage.model_copy(update={"expected": 4})})

    context, ledger, results, ids = collect(snapshots, "l0-004", change=change)
    publish = publisher(ledger)
    raw = candidate("unreturned_connections", [ids[key] for key in ("m1", "l1", "l2", "d1")])
    report = publish(context, (raw,), results, "done")
    assert report.status == "insufficient_evidence"
    assert report.findings[0].counter_evidence_ids == (ids["l9"],)


def test_uncollected_tool_payload_and_knowledge_cannot_support_a_finding(snapshots):
    context, ledger, results, ids = collect(snapshots, "dev-001")
    diagnostics = results[-1].model_copy(update={"source": "runbook:pool", "evidence_ids": ()})
    knowledge_ids = ledger.add_result(context, diagnostics)
    publish = publisher(ledger)
    raw = candidate("missing_index", (ids["m1"], ids["m2"], *knowledge_ids))
    report = publish(context, (raw,), (*results[:2], diagnostics), "done")
    assert report.status == "insufficient_evidence"
    check, = publish.last_validation
    assert check.hard.passed and not check.semantic.passed
