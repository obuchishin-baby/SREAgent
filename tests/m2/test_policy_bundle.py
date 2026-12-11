"""The opt-in reviewer and publisher share one policy revision."""

import pytest

from test_runtime_profile import external_runtime
from test_trace_groups import split_results

from sre_agent.agent.evidence_analysis import analyze
from sre_agent.agent.policy import build_policy_bundle, review_with_policy
from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.runtime import RuntimeConfig, build_runtime
from sre_agent.domain.investigation import ClaimRef
from sre_agent.domain.models import Candidate, Coverage, SourceRecord, ToolResult
from sre_agent.storage.evidence import EvidenceLedger


def _claim(results):
    refs = tuple(ref for result in results for ref in result.evidence_ids)
    return ClaimRef(claim_id="claim", revision=1, candidate=Candidate(
        root_cause_entity="app", granularity="entity", status="supported",
        supporting_evidence_ids=refs,
        propagation_edges=[{"source": "app", "target": "front", "evidence_ids": refs}]))


def test_new_runtime_rejects_mismatched_review_and_publication_versions(tmp_path):
    context, reader = external_runtime(tmp_path)
    config = RuntimeConfig(version="business-investigation-v1", source_version=reader.source,
        prompt_version=context.software_version, strategy="B2-coverage", budget=context.budget,
        review_policy_version="business-policy-v1", publish_policy_version="wrong")
    with pytest.raises(ValueError, match="policy"):
        build_runtime(context, reader, EvidenceLedger(), config)
    coherent = config.model_copy(update={"publish_policy_version": "business-policy-v1"})
    runtime = build_runtime(context, reader, EvidenceLedger(), coherent)
    assert runtime.policy.version == runtime.publisher.policy_version == "business-policy-v1"


def test_unselected_acquired_conflict_blocks_publication():
    scope, ledger, results = split_results()
    claim = _claim(results)
    child = results[1].records[-1]
    downstream = SourceRecord(source_record_id="db-error", entity="db",
        event_time=child.event_time, original_location="traces.parquet",
        content={"phase": "abnormal", "trace_id": "a", "span_id": "db",
                 "parent_span_id": "c", "parent_service": "app", "span_name": "buy",
                 "span_kind": "Server", "status_code": "Error"})
    ledger.add_result(scope, ToolResult(status="ok", source=results[1].source,
        query_window=results[1].query_window, coverage=Coverage(observed=1, expected=1,
            window=results[1].query_window), records=(downstream,)))
    policy = build_policy_bundle("business-policy-v1")
    report = ReportPublisher(ledger, validator=policy.validator, policy_version=policy.version)(
        scope, (claim.candidate,), tuple(results), "candidate_ready")
    assert report.status == "insufficient_evidence"
    assert any("downstream" in gap.lower() or "counter" in gap.lower()
               for gap in report.findings[0].gaps)


def test_changed_claim_cannot_reuse_old_analysis_for_review():
    scope, ledger, results = split_results()
    claim = _claim(results)
    policy = build_policy_bundle("business-policy-v1")
    analysis = analyze(scope, (claim,), ledger, policy_version=policy.version)
    feedback = review_with_policy(scope, claim, analysis, policy)
    assert feedback["rule_version"] == policy.version
    changed = claim.model_copy(update={"revision": 2})
    with pytest.raises(ValueError, match="stale|claim"):
        review_with_policy(scope, changed, analysis, policy)


def test_legacy_evidence_loop_keeps_historic_review_and_publication_versions(tmp_path):
    context, reader = external_runtime(tmp_path)
    config = RuntimeConfig(version="evidence-loop-v1", source_version=reader.source,
        prompt_version=context.software_version, strategy="B2-coverage", budget=context.budget)
    runtime = build_runtime(context, reader, EvidenceLedger(), config)
    assert runtime.rule_version == "external-error-path-v3"
    assert runtime.policy is None
    assert runtime.reviewer is not None
