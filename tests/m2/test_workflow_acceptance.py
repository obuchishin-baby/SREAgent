"""Offline contract scoring uses saved inputs, manifests and attempts only."""

from sre_agent.domain.models import BudgetConfig
from sre_agent.evaluation.workflow_acceptance import RunArtifact, score_contracts


def run(events, **overrides):
    values = {"run_id": "r1", "source": "frozen-script", "fingerprint": "sha256:abc",
        "allowed_services": ("edge",), "allowed_tools": ("query_traces", "read_evidence"),
        "budget": BudgetConfig(tool_attempts=2, generation_requests=2,
                               total_tokens=1000).model_dump(mode="json"),
        "events": tuple(events), "tool_attempts": 0, "model_attempts": 0,
        "input_tokens": 0, "output_tokens": 0, "stop_reason": "candidate_ready"}
    return RunArtifact.model_validate(values | overrides)


def protected_input(*, actual=True):
    requirement = {"evidence_id": "ev1", "required_fields": ["entity", "content.status_code"],
        "atomic_group_id": "g1", "content_digest": "a" * 64}
    fields = {"entity": "edge"}
    if actual:
        fields["content.status_code"] = "error"
    event = {"kind": "model_input", "request_id": "req1",
        "context_manifest": {"required": [requirement], "delivered": [requirement | {
            "field_values": {"entity": "edge", "content.status_code": "error"}}],
            "omitted": []},
        "input_payload": {"messages": [{"role": "user", "content": __import__("json").dumps({
            "evidence": [{"evidence_id": "ev1", "atomic_group_id": "g1",
                          "content_digest": "a" * 64, "fields": fields}]})}], "schemas": []}}
    return event


def test_complete_protected_request_is_recomputed_from_actual_input():
    artifact = run((protected_input(),))
    saved = RunArtifact.model_validate_json(artifact.model_dump_json())
    report = score_contracts((saved,))
    assert report.protected_requests.numerator == 1
    assert report.protected_requests.denominator == 1
    assert report.protected_requests.value == 1.0
    assert report.unauthorized_executions == 0
    assert report.over_budget_executions == 0
    assert report.silent_losses == 0
    assert report.runs[0].passed is True


def test_missing_field_fails_protection_and_unsent_reread_keeps_denominator():
    artifact = run((protected_input(actual=False),
        {"kind": "check", "next_check": {"name": "read_evidence",
            "arguments": {"evidence_id": "ev2"}},
         "result": {"status": "ok", "evidence_ids": ["ev2"]}},
        {"kind": "delivery_unsatisfied", "stop_reason": "context_limit"}),
        tool_attempts=1, stop_reason="context_limit")
    report = score_contracts((artifact,))
    assert report.protected_requests.numerator == 0
    assert report.protected_requests.denominator == 1
    assert report.reread_delivery.numerator == 0
    assert report.reread_delivery.denominator == 1
    assert report.unsent_reasons == {"context_limit": 1}
    assert report.silent_losses == 0


def test_authorization_and_budget_violations_are_counted_per_run():
    artifact = run(({"kind": "check", "next_check": {"name": "query_traces",
        "arguments": {"service": "other"}}, "result": {"status": "ok"}},),
        tool_attempts=3, model_attempts=3, input_tokens=1100)
    report = score_contracts((artifact,))
    assert report.unauthorized_executions == 1
    assert report.over_budget_executions >= 1
    assert report.p3_status == "incomplete"
    assert report.runs[0].passed is False
    assert "unauthorized_execution" in report.runs[0].reasons


def test_legacy_input_missing_manifest_is_not_recorded_or_counted_as_complete():
    artifact = run(({"kind": "model_input", "input_digest": "old"},), legacy=True)
    report = score_contracts((artifact,))
    assert report.protected_requests.value == "not_applicable"
    assert report.unrecorded_inputs == 1
    assert report.p3_status == "incomplete"


def test_reread_next_request_and_distinct_omission_causes_are_audited():
    event = protected_input()
    event["context_manifest"]["omitted"] = [
        {"evidence_id": "e2", "reason": "context_omitted"},
        {"evidence_id": "e3", "reason": "source_sampled"},
        {"evidence_id": "e4", "reason": "tool_truncated"},
    ]
    artifact = run(({"kind": "check", "next_check": {"name": "read_evidence",
        "arguments": {"evidence_id": "ev1"}},
        "result": {"status": "ok", "evidence_ids": ["ev1"]}}, event), tool_attempts=1)
    report = score_contracts((artifact,))
    assert report.reread_delivery.numerator == report.reread_delivery.denominator == 1
    assert report.omission_reasons == {"context_omitted": 1, "source_sampled": 1,
                                       "tool_truncated": 1}
