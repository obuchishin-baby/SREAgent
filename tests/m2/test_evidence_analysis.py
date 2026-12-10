"""Claim analysis uses only this run's acquired ledger and query receipts."""

import pytest

from test_external_validation import external_case
from test_trace_groups import split_results

from sre_agent.agent.evidence_analysis import analyze, analysis_is_current, current_revisions
from sre_agent.domain.investigation import ClaimRef
from sre_agent.domain.models import Candidate, Coverage, SourceRecord, ToolResult


POLICY = "business-policy-v1"


def _claim(results, *, counters=()):
    refs = tuple(ref for result in results for ref in result.evidence_ids)
    return ClaimRef(claim_id="claim", revision=1, candidate=Candidate(
        root_cause_entity="app", granularity="entity", status="supported",
        supporting_evidence_ids=refs, counter_evidence_ids=counters,
        propagation_edges=[{"source": "app", "target": "front", "evidence_ids": refs}],
    ))


def test_cross_query_trace_analysis_records_four_roles_receipts_and_protected_fields():
    scope, ledger, results = split_results()
    analyzed = analyze(scope, (_claim(results),), ledger, policy_version=POLICY)
    support, = [group for group in analyzed.groups if group.role == "support"]
    assert support.atomic and set(support.roles) == {
        "normal_parent", "normal_child", "incident_parent", "incident_child"}
    assert all(len(refs) == 1 for refs in support.roles.values())
    assert len(support.evidence_refs) == 4 and len(support.receipt_refs) == 2
    assert all(support.receipt_ids[ref] for ref in support.evidence_refs)
    required = [item for item in analyzed.requirements if item.atomic_group_id == support.group_id]
    assert len(required) == 4
    assert all({"content.trace_id", "content.status_code", "event_time"} <= set(item.required_fields)
               and len(item.content_digest) == 64 and item.receipt_refs for item in required)
    assert analyzed.completeness.analysis_complete


def test_result_order_does_not_change_group_roles_or_conditions():
    first = split_results()
    second = split_results(reverse=True)
    analyzed = [analyze(scope, (_claim(results),), ledger, policy_version=POLICY)
                for scope, ledger, results in (first, second)]
    def shape(value):
        return [(group.role, {role: len(refs) for role, refs in group.roles.items()})
                for group in value.groups], [(condition.condition, condition.status)
                                             for condition in value.conditions]
    assert shape(analyzed[0]) == shape(analyzed[1])


def test_multiple_complete_operations_are_equivalent_support_options():
    scope, ledger, result, candidate = external_case()
    copied = tuple(row.model_copy(update={
        "source_record_id": "return-" + row.source_record_id,
        "content": {**row.content, "trace_id": "return-" + row.content["trace_id"],
                    "span_name": "return"},
    }) for row in result.records)
    added = result.model_copy(update={"records": copied, "evidence_ids": ()})
    extra = ledger.add_result(scope, added)
    all_refs = (*result.evidence_ids, *extra)
    claim = ClaimRef(claim_id="claim", revision=1, candidate=candidate.model_copy(update={
        "supporting_evidence_ids": all_refs,
        "propagation_edges": (candidate.propagation_edges[0].model_copy(
            update={"evidence_ids": all_refs}),),
    }))
    analyzed = analyze(scope, (claim,), ledger, policy_version=POLICY)
    options = [group for group in analyzed.groups if group.role == "support" and group.atomic]
    assert len(options) == 2
    assert options[1].equivalent_to == options[0].group_id


def test_acquired_counterevidence_is_preserved_outside_support_choice():
    scope, ledger, results = split_results()
    counter = results[1].evidence_ids[-1]
    analyzed = analyze(scope, (_claim(results, counters=(counter,)),), ledger, policy_version=POLICY)
    assert any(group.role == "rebuttal" and counter in group.evidence_refs for group in analyzed.groups)
    assert any(gap.kind == "contradiction" and counter in gap.evidence_refs for gap in analyzed.gaps)
    assert any(item.evidence_id == counter for item in analyzed.requirements)


def test_uncited_failing_downstream_record_still_blocks_favorable_witness():
    scope, ledger, results = split_results()
    incident_child = results[1].records[-1]
    downstream = SourceRecord(source_record_id="downstream", entity="db",
        event_time=incident_child.event_time, original_location="traces.parquet",
        content={"phase": "abnormal", "trace_id": "a", "span_id": "d",
                 "parent_span_id": "c", "parent_service": "app", "span_name": "buy",
                 "span_kind": "Server", "status_code": "Error"})
    added = ToolResult(status="ok", source=results[1].source,
        query_window=results[1].query_window, coverage=Coverage(observed=1, expected=1,
            window=results[1].query_window), records=(downstream,))
    ref, = ledger.add_result(scope, added)
    analyzed = analyze(scope, (_claim(results),), ledger, policy_version=POLICY)
    assert any(gap.kind == "contradiction" and ref in gap.evidence_refs for gap in analyzed.gaps)
    assert any(group.role == "rebuttal" and ref in group.evidence_refs for group in analyzed.groups)
    assert any(item.evidence_id == ref for item in analyzed.requirements)


def test_ambiguous_link_and_missing_record_remain_explicitly_unknown():
    scope, ledger, results = split_results(duplicate=True)
    ambiguous = analyze(scope, (_claim(results),), ledger, policy_version=POLICY)
    assert any(gap.kind == "association_ambiguous" for gap in ambiguous.gaps)
    assert not any(group.role == "support" and group.atomic for group in ambiguous.groups)
    scope, ledger, results = split_results(missing_incident_child=True)
    missing = analyze(scope, (_claim(results),), ledger, policy_version=POLICY)
    assert any(gap.kind == "observation_missing" for gap in missing.gaps)
    assert any(condition.status == "unknown" for condition in missing.conditions)


def test_acquired_witness_missing_from_claim_citations_is_a_citation_gap():
    scope, ledger, results = split_results()
    claim = _claim(results)
    candidate = claim.candidate.model_copy(update={
        "supporting_evidence_ids": claim.candidate.supporting_evidence_ids[:-1]})
    analyzed = analyze(scope, (claim.model_copy(update={"candidate": candidate}),),
                       ledger, policy_version=POLICY)
    assert any(gap.kind == "citation_missing" and
               results[1].evidence_ids[-1] in gap.evidence_refs for gap in analyzed.gaps)


def test_truncated_receipt_keeps_coverage_unknown():
    scope, ledger, result, candidate = external_case(truncated=True)
    claim = ClaimRef(claim_id="claim", revision=1, candidate=candidate)
    analyzed = analyze(scope, (claim,), ledger, policy_version=POLICY)
    assert any(gap.kind == "coverage_unknown" for gap in analyzed.gaps)


def test_analysis_limit_marks_remaining_scope_unexamined(monkeypatch):
    from sre_agent.agent import evidence_analysis
    monkeypatch.setattr(evidence_analysis, "MAX_ANALYSIS_RECORDS", 2)
    scope, ledger, results = split_results()
    analyzed = analyze(scope, (_claim(results),), ledger, policy_version=POLICY)
    assert not analyzed.completeness.analysis_complete
    assert analyzed.completeness.unexamined_scope
    assert analyzed.completeness.limit_reason


def test_new_receipt_coverage_and_same_source_content_change_invalidate_revision():
    scope, ledger, results = split_results()
    claim = _claim(results)
    old = analyze(scope, (claim,), ledger, policy_version=POLICY)
    evidence_revision, claim_revision = current_revisions(scope, (claim,), ledger)
    assert analysis_is_current(old, evidence_revision=evidence_revision,
                               claim_revision=claim_revision, policy_version=POLICY)
    result = results[0]
    fuller = result.model_copy(update={"coverage": Coverage(observed=2, expected=2,
        window=result.query_window)})
    assert ledger.add_result(scope, fuller) == result.evidence_ids
    newer_evidence_revision, _ = current_revisions(scope, (claim,), ledger)
    assert not analysis_is_current(old, evidence_revision=newer_evidence_revision,
                                   claim_revision=claim_revision, policy_version=POLICY)
    changed = result.records[0].model_copy(update={"content": {
        **result.records[0].content, "status_code": "changed"}})
    changed_result = ToolResult(status="ok", source=result.source, query_window=result.query_window,
        coverage=result.coverage, records=(changed,))
    ledger.add_result(scope, changed_result)
    changed_revision, _ = current_revisions(scope, (claim,), ledger)
    assert changed_revision != newer_evidence_revision
    assert not analysis_is_current(old, evidence_revision=changed_revision,
                                   claim_revision=claim_revision, policy_version=POLICY)


def test_policy_and_claim_changes_invalidate_and_unknown_policy_is_rejected():
    scope, ledger, results = split_results()
    claim = _claim(results)
    analyzed = analyze(scope, (claim,), ledger, policy_version=POLICY)
    evidence_revision, _ = current_revisions(scope, (claim,), ledger)
    _, changed_claim_revision = current_revisions(scope, (claim.model_copy(update={"revision": 2}),), ledger)
    assert not analysis_is_current(analyzed, evidence_revision=evidence_revision,
                                   claim_revision=changed_claim_revision, policy_version=POLICY)
    assert not analysis_is_current(analyzed, evidence_revision=evidence_revision,
                                   claim_revision=analyzed.revision.claim_revision, policy_version="next-policy")
    with pytest.raises(ValueError, match="policy"):
        analyze(scope, (claim,), ledger, policy_version="unknown")
