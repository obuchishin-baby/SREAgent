import json

import pytest

from sre_agent.agent import public_validation
from sre_agent.agent.report import ReportPublisher
from sre_agent.domain.models import Candidate, Coverage, RunContext, RunInput, SourceRecord, TimeWindow, ToolResult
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
                        truncated=truncated, coverage=Coverage(observed=len(rows), expected=len(rows), window=window))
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


@pytest.mark.parametrize("first_truncated", [True, False])
def test_requery_keeps_both_coverage_receipts_and_accepts_complete_scope(first_truncated):
    context, ledger, first, candidate = external_case(truncated=first_truncated)
    second = first.model_copy(update={"truncated": not first_truncated})
    assert ledger.add_result(context, second) == first.evidence_ids

    for ref in first.evidence_ids:
        receipts = ledger.receipts_for(context, ref)
        assert len(receipts) == 2
        assert {receipt.truncated for receipt in receipts} == {False, True}
        assert ledger.has_complete_query(context, ref, first.query_window)

    report = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v2)(
        context, (candidate,), (first, second), "candidate_ready")
    assert report.status == "supported"


def test_two_exact_phase_pair_receipts_complete_a_previously_truncated_edge():
    context, ledger, first, candidate = external_case(truncated=True)
    base = {"caller": "front", "callee": "app", "operation": "buy",
            "window_start": context.request.window_start.isoformat(),
            "window_end": context.request.window_end.isoformat()}
    for phase, rows in (("normal", first.records[:2]), ("incident", first.records[2:])):
        precise = ToolResult(status="ok", records=rows, source=first.source,
                             query_window=first.query_window,
                             coverage=Coverage(observed=len(rows), expected=len(rows), window=first.query_window))
        assert ledger.add_result(context, precise, tool_name="query_trace_pairs",
                                 query_arguments=base | {"phase": phase}) == (
                                     first.evidence_ids[:2] if phase == "normal" else first.evidence_ids[2:])
    report = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v2)(
        context, (candidate,), (first,), "candidate_ready")
    assert report.status == "supported"


def test_v3_rejects_complete_error_branch_unrelated_to_alert_but_v2_preserves_history():
    validator = getattr(public_validation, "validate_external_candidate_v3", None)
    assert callable(validator)
    context, _, original, _ = external_case()
    rows = []
    for phase, trace, offset in (("normal", "n", 10), ("abnormal", "a", 70)):
        for entity, span, parent in (("db", "p", ""), ("app", "c", "p")):
            rows.append(SourceRecord(source_record_id=f"{trace}-{entity}", entity=entity,
                event_time=1700000000+offset, original_location="off-alert",
                content={"phase": phase, "trace_id": trace, "span_id": span,
                         "parent_span_id": parent, "parent_service": "db" if parent else None,
                         "span_name": "buy", "status_code": "Error" if phase == "abnormal" else "Unset"}))
    result = ToolResult(status="ok", source=original.source, records=rows,
        query_window=original.query_window,
        coverage=Coverage(observed=len(rows), expected=len(rows), window=original.query_window))
    ledger = EvidenceLedger()
    result = result.model_copy(update={"evidence_ids": ledger.add_result(context, result)})
    candidate = Candidate(root_cause_entity="app", granularity="entity", status="supported",
        supporting_evidence_ids=result.evidence_ids,
        propagation_edges=[{"source": "app", "target": "db", "evidence_ids": result.evidence_ids}])
    old = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v2)(
        context, (candidate,), (result,), "candidate_ready")
    new = ReportPublisher(ledger, validator=validator)(context, (candidate,), (result,), "candidate_ready")
    assert old.status == "supported" and new.status == "insufficient_evidence"
    from sre_agent.evaluation.rule_audit import compare_external_rule_versions
    comparison = compare_external_rule_versions(context, candidate, ledger, (result,))
    assert [comparison[version]["status"] for version in ("v1", "v2", "v3")] == [
        "accept", "accept", "reject"]


def test_v3_accepts_linked_multihop_path_from_root_to_alert():
    validator = getattr(public_validation, "validate_external_candidate_v3", None)
    assert callable(validator)
    context, _, original, base = external_case()
    rows = list(original.records)
    for phase, trace, offset in (("normal", "n", 10), ("abnormal", "a", 70)):
        rows.append(SourceRecord(source_record_id=f"{trace}-db", entity="db",
            event_time=1700000000+offset, original_location="multi-hop",
            content={"phase": phase, "trace_id": trace, "span_id": "d",
                     "parent_span_id": "c", "parent_service": "app", "span_name": "sql",
                     "status_code": "Error" if phase == "abnormal" else "Unset"}))
    result = ToolResult(status="ok", source=original.source, records=rows,
        query_window=original.query_window,
        coverage=Coverage(observed=len(rows), expected=len(rows), window=original.query_window))
    ledger = EvidenceLedger()
    refs = ledger.add_result(context, result)
    result = result.model_copy(update={"evidence_ids": refs})
    app_front = refs[:4]
    db_app = (refs[1], refs[3], refs[4], refs[5])
    candidate = Candidate(root_cause_entity="db", granularity="entity", status="supported",
        supporting_evidence_ids=refs,
        propagation_edges=[{"source": "db", "target": "app", "evidence_ids": db_app},
                           {"source": "app", "target": "front", "evidence_ids": app_front}])
    report = ReportPublisher(ledger, validator=validator)(context, (candidate,), (result,), "candidate_ready")
    assert report.status == "supported"


def test_v3_rejects_reversed_propagation_direction():
    context, ledger, result, candidate = external_case(reverse=True)
    report = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v3)(
        context, (candidate,), (result,), "candidate_ready")
    assert report.status == "insufficient_evidence"


@pytest.mark.parametrize("bad_first", [True, False])
def test_v3_finds_complete_equivalent_witness_regardless_of_record_order(bad_first):
    context, _, good, _ = external_case()
    bad = tuple(record.model_copy(update={"source_record_id": "bad-" + record.source_record_id,
        "content": record.content | {"trace_id": "bad-" + record.content["trace_id"]}})
        for record in good.records)
    ledger = EvidenceLedger()
    partial = ToolResult(status="ok", source=good.source, records=bad,
        query_window=good.query_window, truncated=True,
        coverage=Coverage(observed=4, expected=4, window=good.query_window))
    complete = good.model_copy(update={"evidence_ids": ()})
    bad_refs = ledger.add_result(context, partial)
    good_refs = ledger.add_result(context, complete)
    ordered = (bad_refs, good_refs) if bad_first else (good_refs, bad_refs)
    candidate = Candidate(root_cause_entity="app", granularity="entity", status="supported",
        supporting_evidence_ids=(*ordered[0], *ordered[1]),
        propagation_edges=[{"source": "app", "target": "front",
                            "evidence_ids": (*ordered[0], *ordered[1])}])
    results = (partial.model_copy(update={"evidence_ids": bad_refs}),
               complete.model_copy(update={"evidence_ids": good_refs}))
    report = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v3)(
        context, (candidate,), results, "candidate_ready")
    assert report.status == "supported"


def test_v3_checks_downstream_conflict_across_all_equivalent_witnesses():
    context, _, original, _ = external_case()
    alternate = [record.model_copy(update={"source_record_id": "other-" + record.source_record_id,
        "content": record.content | {"trace_id": "other-" + record.content["trace_id"]}})
        for record in original.records]
    downstream = alternate[-1].model_copy(update={"source_record_id": "other-db", "entity": "db",
        "content": alternate[-1].content | {"span_id": "d", "parent_span_id": "c",
                                             "parent_service": "app"}})
    rows = (*original.records, *alternate, downstream)
    result = ToolResult(status="ok", source=original.source, records=rows,
        query_window=original.query_window,
        coverage=Coverage(observed=len(rows), expected=len(rows), window=original.query_window))
    ledger = EvidenceLedger()
    refs = ledger.add_result(context, result)
    result = result.model_copy(update={"evidence_ids": refs})
    candidate = Candidate(root_cause_entity="app", granularity="entity", status="supported",
        supporting_evidence_ids=refs,
        propagation_edges=[{"source": "app", "target": "front", "evidence_ids": refs[:8]}])
    old = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v2)(
        context, (candidate,), (result,), "candidate_ready")
    new = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v3)(
        context, (candidate,), (result,), "candidate_ready")
    assert old.status == "supported" and new.status == "insufficient_evidence"


def test_v3_bounded_witness_search_fails_conservatively():
    context, _, original, _ = external_case()
    rows = []
    for phase, base in (("normal", original.records[:2]), ("incident", original.records[2:])):
        for index in range(17):
            rows.extend(record.model_copy(update={"source_record_id": f"{phase}-{index}-{record.entity}",
                "content": record.content | {"trace_id": f"{phase}-{index}"}}) for record in base)
    result = ToolResult(status="ok", source=original.source, records=rows,
        query_window=original.query_window,
        coverage=Coverage(observed=len(rows), expected=len(rows), window=original.query_window))
    ledger = EvidenceLedger()
    refs = ledger.add_result(context, result)
    result = result.model_copy(update={"evidence_ids": refs})
    candidate = Candidate(root_cause_entity="app", granularity="entity", status="supported",
        supporting_evidence_ids=refs,
        propagation_edges=[{"source": "app", "target": "front", "evidence_ids": refs}])
    publisher = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v3)
    report = publisher(context, (candidate,), (result,), "candidate_ready")
    assert report.status == "insufficient_evidence"
    assert "search limit" in str(publisher.last_validation[0].semantic.reasons).lower()


def test_rule_audit_distinguishes_unknown_not_applicable_and_exact_type_rejection():
    from sre_agent.evaluation.rule_audit import compare_external_rule_versions

    context, ledger, result, candidate = external_case(truncated=True)
    unknown = compare_external_rule_versions(context, candidate, ledger, (result,))
    assert all(item["status"] == "unknown" for item in unknown.values())
    local_context = context.model_copy(update={"software_version": "local-lab-v1"})
    not_applicable = compare_external_rule_versions(local_context, candidate, ledger, (result,))
    assert all(item["status"] == "not_applicable" for item in not_applicable.values())

    exact = candidate.model_copy(update={"mechanism": "HTTPResponseReplaceCode",
                                         "granularity": "mechanism"})
    rejected = compare_external_rule_versions(context, exact, ledger, (result,))
    assert all(item["status"] == "reject" and item["supported_granularity"] is None
               for item in rejected.values())


def test_legacy_external_rule_keeps_first_read_truncation_semantics():
    context, ledger, first, candidate = external_case(truncated=True)
    ledger.add_result(context, first.model_copy(update={"truncated": False}))
    report = ReportPublisher(ledger, validator=public_validation.validate_external_candidate)(
        context, (candidate,), (first,), "candidate_ready")
    assert report.status == "insufficient_evidence"


def test_narrow_complete_receipt_does_not_prove_whole_investigation_window():
    context, ledger, first, candidate = external_case(truncated=True)
    narrow = TimeWindow(start=1700000060, end=1700000120)
    incident = first.records[2:]
    refs = ledger.add_result(context, ToolResult(status="ok", records=incident,
        source=first.source, query_window=narrow,
        coverage=Coverage(observed=len(incident), expected=len(incident), window=narrow)))
    assert refs == first.evidence_ids[2:]
    assert all(ledger.has_complete_query(context, ref, narrow) for ref in refs)
    assert all(not ledger.has_complete_query(context, ref, first.query_window) for ref in refs)
    report = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v2)(
        context, (candidate,), (first,), "candidate_ready")
    assert report.status == "insufficient_evidence"


def test_source_sampling_cannot_be_repaired_by_tool_level_completion():
    context, ledger, first, _ = external_case(truncated=True)
    sampled = first.model_copy(update={"truncated": False,
        "coverage": Coverage(observed=4, expected=6, window=first.query_window)})
    refs = ledger.add_result(context, sampled)
    assert all(not ledger.has_complete_query(context, ref, first.query_window) for ref in refs)


def test_receipt_without_coverage_does_not_claim_a_complete_scope():
    context, _, first, _ = external_case()
    ledger = EvidenceLedger()
    ref, = ledger.add_result(context, first.model_copy(update={
        "records": (first.records[0],), "coverage": None}))
    assert not ledger.has_complete_query(context, ref, first.query_window)


def test_failed_receipt_cannot_prove_complete_coverage_on_replay():
    context, ledger, first, _ = external_case()
    ref = first.evidence_ids[0]
    receipt = ledger.receipts_for(context, ref)[0].model_dump(mode="json")
    restored = EvidenceLedger.restore(context,
        [ledger.read(context, ref).model_dump(mode="json")],
        [{"query_receipts": [receipt | {"status": "error", "evidence_ids": [ref]}]}])
    assert not restored.has_complete_query(context, ref, first.query_window)


def test_exact_trace_filter_does_not_prove_broader_service_scope():
    context, _, first, _ = external_case()
    ledger = EvidenceLedger()
    ref, = ledger.add_result(context, first.model_copy(update={
        "records": (first.records[0],)}), tool_name="query_traces",
        query_arguments={"service": "front", "trace_id": "n"})
    assert ledger.has_complete_query(context, ref, first.query_window,
                                     required_arguments={"service": "front", "trace_id": "n"})
    assert not ledger.has_complete_query(context, ref, first.query_window,
                                         required_arguments={"service": "front"})
    assert not ledger.has_complete_query(context, ref, first.query_window,
                                         required_arguments={"service": "app", "trace_id": "n"})


def test_same_source_key_with_changed_content_keeps_both_versions_and_conflict():
    context, ledger, first, _ = external_case()
    changed = first.records[0].model_copy(update={
        "content": {**first.records[0].content, "status_code": "Error"}})
    result = ToolResult(status="ok", records=(changed,), source=first.source,
                        query_window=first.query_window)
    new_ref, = ledger.add_result(context, result)
    original_ref = first.evidence_ids[0]
    assert new_ref != original_ref
    assert ledger.read(context, original_ref).content["status_code"] == "Unset"
    assert ledger.read(context, new_ref).content["status_code"] == "Error"
    assert ledger.read(context, original_ref).content_digest != ledger.read(context, new_ref).content_digest
    assert set(ledger.conflicting_refs(context, original_ref)) == {original_ref, new_ref}


def test_conflicting_source_versions_cannot_validate_as_complete_support():
    context, ledger, first, candidate = external_case()
    changed = first.records[0].model_copy(update={
        "content": {**first.records[0].content, "status_code": "Error"}})
    ledger.add_result(context, ToolResult(status="ok", records=(changed,), source=first.source,
                                          query_window=first.query_window))
    report = ReportPublisher(ledger, validator=public_validation.validate_external_candidate_v2)(
        context, (candidate,), (first,), "candidate_ready")
    assert report.status == "insufficient_evidence"


def test_receipt_retains_query_parameters_status_duration_and_source_sampling():
    context, ledger, first, _ = external_case(truncated=True)
    query = {"service": "front", "window_start": "2023-11-14T22:13:20Z",
             "window_end": "2023-11-14T22:15:20Z"}
    result = first.model_copy(update={"truncated": False, "source_sampled": True})
    refs = ledger.add_result(context, result, tool_name="query_traces",
                             query_arguments=query, duration_seconds=0.25)
    receipt = ledger.receipts_for(context, refs[0])[-1]
    assert receipt.tool_name == "query_traces"
    assert receipt.query_arguments == query
    assert receipt.status == "ok" and receipt.duration_seconds == 0.25
    assert receipt.source_sampled is True and receipt.truncated is False
    assert not ledger.has_complete_query(context, refs[0], first.query_window)


def test_receipts_and_conflicts_survive_event_replay_with_legacy_evidence():
    context, ledger, first, _ = external_case(truncated=True)
    ledger.add_result(context, first.model_copy(update={"truncated": False}))
    changed = first.records[0].model_copy(update={
        "content": {**first.records[0].content, "status_code": "Error"}})
    conflict, = ledger.add_result(context, ToolResult(status="ok", records=(changed,),
        source=first.source, query_window=first.query_window))
    refs = (*first.evidence_ids, conflict)
    records = [ledger.read(context, ref).model_dump(mode="json") for ref in refs]
    events = [{"kind": "check", "query_receipts": [r.model_dump(mode="json") | {"future_field": 1}
               for r in ledger.all_receipts(context)]}]
    restored = EvidenceLedger.restore(context, records, events)
    assert len(restored.receipts_for(context, first.evidence_ids[0])) == 2
    assert not restored.has_complete_query(context, first.evidence_ids[0], first.query_window)
    assert restored.has_complete_query(context, first.evidence_ids[1], first.query_window)
    assert set(restored.conflicting_refs(context, conflict)) == {first.evidence_ids[0], conflict}
    old_row = {key: value for key, value in records[0].items()
               if key not in {"content_digest", "source_sampled"}}
    legacy = EvidenceLedger.restore(context, [old_row | {"future_field": "ignored"}],
                                    [{"kind": "check"}])
    assert len(legacy.receipts_for(context, first.evidence_ids[0])) == 1
    assert legacy.receipts_for(context, first.evidence_ids[0])[0].schema_version == 1
    assert not legacy.has_complete_query(context, first.evidence_ids[0], first.query_window)


def test_registry_records_canonical_query_parameters_and_elapsed_time():
    from sre_agent.tools.registry import ToolRegistry

    context, _, first, _ = external_case()

    class Reader:
        public_multimodal = True
        cases = {}

        def read(self, _context, modality, service, window, *, match):
            assert modality == "traces" and service == "front" and match == {}
            return first.model_copy(update={"records": (first.records[0],),
                                            "query_window": window, "evidence_ids": ()})

    ledger = EvidenceLedger()
    registry = ToolRegistry(context, Reader(), ledger=ledger)
    result = registry.dispatch("query_traces", {"service": "front",
        "window_start": context.request.window_start.isoformat(),
        "window_end": context.request.window_end.isoformat()})
    receipt, = ledger.receipts_for(context, result.evidence_ids[0])
    assert receipt.tool_name == "query_traces"
    assert receipt.query_arguments["service"] == "front"
    assert TimeWindow.model_validate({"start": receipt.query_arguments["window_start"],
                                      "end": receipt.query_arguments["window_end"]}) == first.query_window
    assert receipt.duration_seconds is not None and receipt.duration_seconds >= 0


def test_worker_check_event_persists_only_new_receipts_for_replay():
    from sre_agent.agent.runner import InvestigationEvent, Phase
    from sre_agent.worker import check_event_payload

    context, ledger, first, _ = external_case(truncated=True)
    event = InvestigationEvent(Phase.COLLECT, "check", result=first)
    seen = set()
    payload, ids = check_event_payload(event, context, ledger, seen)
    assert payload["event_schema_version"] == 2
    assert len(payload["query_receipts"]) == 1
    seen.update(ids)

    ledger.add_result(context, first.model_copy(update={"truncated": False}))
    payload2, ids2 = check_event_payload(event, context, ledger, seen)
    assert len(payload2["query_receipts"]) == 1
    assert ids2 != ids
    restored = EvidenceLedger.restore(context,
        [ledger.read(context, ref).model_dump(mode="json") for ref in first.evidence_ids],
        [payload, payload2])
    assert restored.has_complete_query(context, first.evidence_ids[0], first.query_window)


def test_empty_query_has_a_replayable_receipt_distinct_from_never_queried():
    from sre_agent.agent.runner import InvestigationEvent, Phase
    from sre_agent.domain.ports import ToolAction
    from sre_agent.tools.registry import ToolRegistry
    from sre_agent.worker import check_event_payload

    context, _, first, _ = external_case()

    class Reader:
        public_multimodal = True
        cases = {}

        def read(self, _context, modality, service, window, *, match):
            return ToolResult(status="empty", source=first.source, query_window=window,
                              coverage=Coverage(observed=0, expected=0, window=window))

    ledger = EvidenceLedger()
    action = ToolAction(name="query_traces", arguments={"service": "front",
        "window_start": context.request.window_start.isoformat(),
        "window_end": context.request.window_end.isoformat()})
    result = ToolRegistry(context, Reader(), ledger=ledger).dispatch(action.name, action.arguments)
    assert result.status == "empty" and not result.evidence_ids
    receipt, = ledger.all_receipts(context)
    assert receipt.status == "empty" and receipt.evidence_ids == ()
    payload, ids = check_event_payload(
        InvestigationEvent(Phase.COLLECT, "check", next_check=action, result=result),
        context, ledger, set())
    assert ids == {receipt.receipt_id}
    assert payload["query_receipts"][0]["receipt_id"] == receipt.receipt_id
    restored = EvidenceLedger.restore(context, [], [payload])
    assert restored.all_receipts(context)[0].status == "empty"


def test_new_and_legacy_event_versions_restart_without_requery(tmp_path):
    from sre_agent.agent.runner import InvestigationEvent, Phase
    from sre_agent.settings import RunSettings
    from sre_agent.worker import worker_event_payload

    context, ledger, first, _ = external_case(truncated=True)
    ledger.add_result(context, first.model_copy(update={"truncated": False}))
    event = InvestigationEvent(Phase.COLLECT, "check", result=first)
    old = RunSettings(dataset_snapshot_id="external-999", allowed_services=("front", "app", "db"))
    new = old.model_copy(update={"evidence_event_version": 2})
    assert old.evidence_event_version == 1
    assert new.evidence_event_version == 2

    new_payload, new_ids = worker_event_payload(event, context, ledger, set(), new)
    old_payload, old_ids = worker_event_payload(event, context, ledger, set(), old)
    assert len(new_ids) == 2 and len(new_payload["query_receipts"]) == 2
    assert old_ids == set() and "query_receipts" not in old_payload

    records = [ledger.read(context, ref).model_dump(mode="json") for ref in first.evidence_ids]
    archive = tmp_path / "saved-task.json"
    archive.write_text(json.dumps({"evidence": records, "events": [new_payload]}))
    saved = json.loads(archive.read_text())
    replayed = EvidenceLedger.restore(context, saved["evidence"], saved["events"])
    assert replayed.has_complete_query(context, first.evidence_ids[0], first.query_window)

    legacy = EvidenceLedger.restore(context, records,
        [{"kind": "check", "unknown_future_field": {"x": 1}}])
    assert len(legacy.receipts_for(context, first.evidence_ids[0])) == 1
    assert not legacy.has_complete_query(context, first.evidence_ids[0], first.query_window)


def test_v2_prompt_allows_supported_entity_with_unknown_fault_type():
    from sre_agent.agent.context import build_context
    context, _, _, _ = external_case()
    rules = build_context(context, "VERIFY", [], [], [], limit=24000)[0]["content"]
    assert "propagation_edges" in rules
    assert "service-level" in rules
