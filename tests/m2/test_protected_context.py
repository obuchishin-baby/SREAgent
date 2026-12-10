"""Protected model inputs carry literal evidence fields and receipt provenance."""

import json

from test_external_validation import external_case
from test_trace_groups import split_results

from sre_agent.agent.context import build_protected_context, estimate_tokens
from sre_agent.agent.evidence_analysis import analyze
from sre_agent.domain.investigation import ClaimRef, ContextBlocked, ContextPackage, InvestigationState
from sre_agent.domain.models import Candidate, Coverage, SourceRecord, ToolResult
from sre_agent.storage.evidence import EvidenceLedger


def _claim(results, *, counters=()):
    refs = tuple(ref for result in results for ref in result.evidence_ids)
    return ClaimRef(claim_id="claim", revision=1, candidate=Candidate(
        root_cause_entity="app", granularity="entity", status="supported",
        supporting_evidence_ids=refs, counter_evidence_ids=counters,
        propagation_edges=[{"source": "app", "target": "front", "evidence_ids": refs}]))


def _build(scope, ledger, claim, *, delivery_plan=None, limit=20_000):
    analysis = analyze(scope, (claim,), ledger, policy_version="business-policy-v1")
    state = InvestigationState(scope=scope, activity="specialist", active_claims=(claim,), budget_ref="b")
    package = build_protected_context(state, analysis, ledger,
        analysis.requirements if delivery_plan is None else delivery_plan, schemas=[], limit=limit)
    return analysis, package


def test_cross_query_four_role_fields_and_receipts_are_in_actual_message():
    scope, ledger, results = split_results()
    analysis, package = _build(scope, ledger, _claim(results))
    assert isinstance(package, ContextPackage)
    payload = json.loads(package.messages[1]["content"])
    delivered = {item["evidence_id"]: item for item in payload["evidence"]}
    assert set(delivered) == {ref for result in results for ref in result.evidence_ids}
    for ref, item in delivered.items():
        raw = ledger.read(scope, ref)
        assert item["fields"]["content.trace_id"] == raw.content["trace_id"]
        assert item["fields"]["content.status_code"] == raw.content["status_code"]
        assert item["content_digest"] == raw.content_digest
        assert item["receipt_refs"]
    assert set(payload["receipts"]) == {
        receipt.receipt_id for receipt in ledger.all_receipts(scope)}
    assert all(record.field_values["content.trace_id"] == ledger.read(scope, record.evidence_id).content["trace_id"]
               for record in package.manifest.delivered)
    assert package.estimated_usage == estimate_tokens(package.messages, [], propagation=True)
    assert package.estimated_usage <= 20_000


def test_log_rebuttal_unicode_range_metric_dimension_and_diagnostic_field_survive():
    scope, ledger, results = split_results()
    message = "数据库连接已释放，错误仍在持续"
    records = [
        ("logs", {"event": "return", "connection_id": "conn-7", "message": message}),
        ("metrics", {"signal": "pool_in_use", "dimension": {"pool": "primary"}, "value": 9}),
        ("diagnostics", {"checked_out": False, "pool_id": "primary"}),
    ]
    refs = []
    for index, (modality, content) in enumerate(records):
        raw = SourceRecord(source_record_id=f"extra-{index}", entity="app",
            event_time=results[1].records[-1].event_time,
            original_location=f"{modality}.jsonl", content=content)
        result = ToolResult(status="ok", source=f"snapshot:external-999:{modality}",
            query_window=results[1].query_window,
            coverage=Coverage(observed=1, expected=1, window=results[1].query_window),
            records=(raw,))
        refs.extend(ledger.add_result(scope, result))
    claim = _claim(results, counters=tuple(refs))
    analysis = analyze(scope, (claim,), ledger, policy_version="business-policy-v1")
    start = len("数据库".encode("utf-8"))
    end = start + len("连接已释放".encode("utf-8"))
    plan = tuple(item.model_copy(update={"text_range": (start, end)}) if item.evidence_id == refs[0]
                 else item for item in analysis.requirements)
    _, package = _build(scope, ledger, claim, delivery_plan=plan)
    assert isinstance(package, ContextPackage)
    evidence = {item["evidence_id"]: item for item in json.loads(package.messages[1]["content"])["evidence"]}
    assert evidence[refs[0]]["fields"]["content.message"] == message
    assert evidence[refs[0]]["text_excerpt"]["text"] == "连接已释放"
    assert evidence[refs[1]]["fields"]["content.dimension"] == {"pool": "primary"}
    assert evidence[refs[2]]["fields"]["content.checked_out"] is False
    assert {ref for ref in refs} <= {item.evidence_id for item in package.manifest.delivered}


def test_single_atomic_group_over_limit_returns_blocked_without_partial_delivery():
    scope, ledger, results = split_results()
    _, package = _build(scope, ledger, _claim(results), limit=180)
    assert isinstance(package, ContextBlocked)
    assert package.reason == "context_limit"
    assert package.unsatisfied_requirements


def test_equivalent_support_chooses_smaller_serialized_witness():
    scope, _, original, candidate = external_case()
    ledger = EvidenceLedger()
    options = {}
    for operation, trace_prefix in (("a", "very-long-" * 150), ("z", "s-")):
        rows = tuple(row.model_copy(update={
            "source_record_id": operation + row.source_record_id,
            "content": {**row.content, "span_name": operation,
                        "trace_id": trace_prefix + row.content["trace_id"]},
        }) for row in original.records)
        result = original.model_copy(update={"records": rows, "evidence_ids": ()})
        options[operation] = ledger.add_result(scope, result)
    refs = (*options["a"], *options["z"])
    claim = ClaimRef(claim_id="claim", revision=1, candidate=candidate.model_copy(update={
        "supporting_evidence_ids": refs,
        "propagation_edges": (candidate.propagation_edges[0].model_copy(
            update={"evidence_ids": refs}),),
    }))
    _, package = _build(scope, ledger, claim, limit=20_000)
    assert isinstance(package, ContextPackage)
    delivered = {item.evidence_id for item in package.manifest.delivered}
    assert delivered == set(options["z"])
    assert {item.evidence_id for item in package.manifest.omitted
            if item.reason == "context_omitted"} == set(options["a"])


def test_upstream_sampling_and_tool_truncation_are_not_labeled_context_omission():
    scope, ledger, result, candidate = external_case(truncated=True)
    claim = ClaimRef(claim_id="claim", revision=1, candidate=candidate)
    _, package = _build(scope, ledger, claim)
    assert isinstance(package, ContextPackage)
    assert any(item.reason == "tool_truncated" for item in package.manifest.omitted)
    assert not any(item.reason == "context_omitted" for item in package.manifest.omitted)
