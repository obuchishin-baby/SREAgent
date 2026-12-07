import json

import pytest

from sre_agent.agent import public_validation
from sre_agent.agent.report import ReportPublisher
from sre_agent.domain.models import Candidate, RunContext, RunInput, SourceRecord, TimeWindow, ToolResult
from sre_agent.storage.evidence import EvidenceLedger


def external_case(*, removed=False, reverse=False, mechanism=None, unlinked=False, truncated=False):
    window = TimeWindow(start=1700000000, end=1700000120)
    context = RunContext(run_id="external", dataset_snapshot_id="external-999", software_version="ops-lite-v2",
        allowed_services={"front", "app", "db"}, request=RunInput(alert="errors", alert_service="front",
        window_start=window.start, window_end=window.end))
    rows = []
    for phase, trace, offset in (("normal", "n", 10), ("abnormal", "a", 70)):
        for service, span, parent in (("front", "p", ""), ("app", "c", "p")):
            rows.append(SourceRecord(source_record_id=trace+span, entity=service,
                event_time=1700000000+offset, original_location="traces.parquet",
                content={"phase": phase, "trace_id": trace, "span_id": span,
                    "parent_span_id": "missing" if unlinked else parent,
                    "parent_service": "front" if parent else None, "span_name": "buy",
                    "span_kind": "Server", "status_code": "Error" if phase == "abnormal" else "Unset"}))
    if removed:
        rows.pop()
    result = ToolResult(status="ok", records=rows, source="snapshot:external-999:traces", query_window=window,
                        truncated=truncated)
    ledger = EvidenceLedger()
    refs = ledger.add_result(context, result)
    result = result.model_copy(update={"evidence_ids": refs})
    edge = {"source": "front" if reverse else "app", "target": "app" if reverse else "front",
            "evidence_ids": refs}
    candidate = Candidate(root_cause_entity="app", granularity="mechanism" if mechanism else "entity",
        mechanism=mechanism, status="supported", supporting_evidence_ids=refs, propagation_edges=[edge])
    return context, ledger, result, candidate


@pytest.mark.parametrize("removed,reverse,unlinked,expected", [
    (False, False, False, True), (True, False, False, False),
    (False, True, False, False), (False, False, True, False),
])
def test_external_error_path_requires_linked_cited_pairs(removed, reverse, unlinked, expected):
    validator = getattr(public_validation, "validate_external_candidate", None)
    assert callable(validator), "external publication rules are missing"
    context, ledger, result, candidate = external_case(removed=removed, reverse=reverse, unlinked=unlinked)
    publisher = ReportPublisher(ledger, validator=validator)
    report = publisher(context, (candidate,), (result,), "candidate_ready")
    assert (report.status == "supported") == expected
    if expected:
        assert report.findings[0].mechanism is None
        assert report.findings[0].propagation_edges == candidate.propagation_edges
        assert "external-error-path-v1" in report.findings[0].rationale


def test_errors_do_not_prove_precise_injection_type_or_allow_invalid_edge_refs():
    validator = getattr(public_validation, "validate_external_candidate", None)
    assert callable(validator), "external publication rules are missing"
    context, ledger, result, candidate = external_case(mechanism="HTTPResponseReplaceCode")
    publisher = ReportPublisher(ledger, validator=validator)
    assert publisher(context, (candidate,), (result,), "candidate_ready").status == "insufficient_evidence"
    _, _, _, entity = external_case()
    broken = candidate.model_copy(update={"mechanism": None, "granularity": "entity",
        "propagation_edges": [entity.propagation_edges[0].model_copy(update={"evidence_ids": ("fake",)})]})
    assert publisher(context, (broken,), (result,), "candidate_ready").status == "insufficient_evidence"


def test_external_strategy_selects_the_external_publication_rules(tmp_path):
    from test_evidence_followup import trace_case
    from sre_agent.tools.snapshots import SnapshotReader
    from sre_agent.evaluation.public_batch import _run_case
    from sre_agent.domain.models import BudgetConfig
    from sre_agent.domain.ports import GenerationResponse, TokenUsage

    trace_case(tmp_path, 90)
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["source"] = "ops-lite-telemetry-v1"
    path.write_text(json.dumps(manifest))
    path = tmp_path / "c/traces.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        row["content"]["span_name"] = "buy"
        row["content"]["status_code"] = "Error" if row["content"]["trace_id"] == "1" else "Unset"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    class EvidenceModel:
        def generate(self, messages, schemas, max_tokens):
            state = json.loads(messages[1]["content"])
            refs = [ref for observation in state["observations"]
                    if observation["source"].endswith(":traces") for ref in observation["evidence_ids"]]
            return GenerationResponse(output=Candidate(root_cause_entity="middle", granularity="entity",
                status="supported", supporting_evidence_ids=refs, propagation_edges=[{
                    "source": "middle", "target": "edge", "evidence_ids": refs}]),
                usage=TokenUsage(input_tokens=100, output_tokens=50))

    row = _run_case({"alert_service": "edge", "alert": "errors", "prompt_version": "ops-lite-v2"},
        SnapshotReader(tmp_path), EvidenceModel(), BudgetConfig(input_tokens=24000, tool_record_limit=6),
        "c", "external-entry", {"strategy": "B2-coverage", "knowledge_mode": "off", "knowledge_version": None}, None)
    assert row["report"]["status"] == "supported"
    assert "external-error-path-v1" in row["report"]["findings"][0]["rationale"]


def test_publication_scoring_reports_independent_errors_and_missing_type_labels():
    from sre_agent.evaluation.ops_lite import score_saved_run
    context, ledger, result, candidate = external_case()
    report = ReportPublisher(ledger, validator=public_validation.validate_external_candidate)(
        context, (candidate,), (result,), "candidate_ready")
    row = {"status": "completed", "raw_candidate": candidate.model_dump(mode="json"),
           "report": report.model_dump(mode="json"), "events": [{"result": result.model_dump(mode="json")} ]}
    answer = {"root_services": ["db"], "fault_types": [], "edges": [["db", "front"]],
              "process_applicable": True}
    score = score_saved_run(answer, row, [r.model_dump(mode="json") for r in result.records], publication=True)
    assert score["published"] and score["published_service_hit"] is False
    assert score["published_edge_hits"] == 0
    assert score["type_hit"] is None


def test_truncated_error_samples_cannot_exclude_a_deeper_source():
    context, ledger, result, candidate = external_case(truncated=True)
    report = ReportPublisher(ledger, validator=public_validation.validate_external_candidate)(
        context, (candidate,), (result,), "candidate_ready")
    assert report.status == "insufficient_evidence"


def test_v2_prompt_allows_supported_entity_with_unknown_fault_type():
    from sre_agent.agent.context import build_context
    context, _, _, _ = external_case()
    rules = build_context(context, "VERIFY", [], [], [], limit=24000)[0]["content"]
    assert "propagation_edges" in rules
    assert "service-level" in rules
