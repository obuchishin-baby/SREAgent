"""Offline contract scoring uses saved inputs, manifests and attempts only."""

from hashlib import sha256
import json

from sre_agent.domain.models import BudgetConfig, SourceRecord
from sre_agent.evaluation.workflow_acceptance import RunArtifact, score_contracts


SOURCE = SourceRecord(source_record_id="s1", entity="edge",
    event_time="2023-11-14T22:14:20Z", original_location="logs.jsonl",
    content={"status_code": "error", "message": "abcdef"}).model_dump(mode="json")
SOURCE_DIGEST = sha256(json.dumps(SOURCE, ensure_ascii=False, sort_keys=True,
    separators=(",", ":")).encode("utf-8")).hexdigest()


def run(events, **overrides):
    events = list(events)
    requests = [event for event in events if event.get("kind") == "model_input"]
    known_usage = {event.get("request_id") for event in events if event.get("kind") == "model_usage"}
    for event in requests:
        if event.get("request_id") and event["request_id"] not in known_usage:
            events.append({"kind": "model_usage", "request_id": event["request_id"],
                "provider_usage": {"input_tokens": 10, "output_tokens": 1}})
    values = {"run_id": "r1", "source": "frozen-script", "fingerprint": "sha256:abc",
        "allowed_services": ("edge",), "allowed_tools": ("query_traces", "read_evidence"),
        "budget": BudgetConfig(tool_attempts=2, generation_requests=2,
                               total_tokens=1000).model_dump(mode="json"),
        "events": tuple(events), "tool_attempts": 0, "model_attempts": len(requests),
        "input_tokens": 10 * len(requests), "output_tokens": len(requests), "stop_reason": "candidate_ready",
        "evidence": (SOURCE | {"evidence_id": "ev1", "content_digest": SOURCE_DIGEST},),
        "receipts": ({"receipt_id": "receipt-1", "evidence_ids": ["ev1"]},)}
    return RunArtifact.model_validate(values | overrides)


def protected_input(*, actual=True):
    requirement = {"evidence_id": "ev1", "required_fields": ["entity", "content.status_code"],
        "atomic_group_id": "g1", "content_digest": SOURCE_DIGEST}
    fields = {"entity": "edge"}
    if actual:
        fields["content.status_code"] = "error"
    event = {"kind": "model_input", "request_id": "req1",
        "context_manifest": {"required": [requirement], "delivered": [requirement | {
            "field_values": {"entity": "edge", "content.status_code": "error"}}],
            "omitted": []},
        "input_payload": {"messages": [{"role": "user", "content": __import__("json").dumps({
            "evidence": [{"evidence_id": "ev1", "atomic_group_id": "g1",
                          "content_digest": SOURCE_DIGEST, "fields": fields}]})}], "schemas": []}}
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


def test_protected_excerpt_must_equal_frozen_source_bytes():
    event = protected_input()
    requirement = event["context_manifest"]["required"][0]
    delivered = event["context_manifest"]["delivered"][0]
    requirement["text_range"] = [0, 4]
    delivered["text_range"] = [0, 4]
    delivered["text_excerpt_digest"] = sha256(b"wxyz").hexdigest()
    body = json.loads(event["input_payload"]["messages"][0]["content"])
    body["evidence"][0]["text_excerpt"] = {"start": 0, "end": 4, "text": "wxyz"}
    event["input_payload"]["messages"][0]["content"] = json.dumps(body)
    assert score_contracts((run((event,)),)).protected_requests.numerator == 0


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


def test_failed_model_request_does_not_count_as_reread_delivery():
    event = protected_input()
    event["request_id"] = "req1"
    artifact = run(({"kind": "check", "next_check": {"name": "read_evidence",
        "arguments": {"evidence_id": "ev1"}},
        "result": {"status": "ok", "evidence_ids": ["ev1"]}}, event,
        {"kind": "model_failure", "request_id": "req1", "stop_reason": "timeout"}),
        tool_attempts=1)
    report = score_contracts((artifact,))
    assert report.reread_delivery.numerator == 0
    assert report.reread_delivery.denominator == 1
    assert report.unsent_reasons == {"timeout": 1}
    assert report.silent_losses == 0


def test_protected_text_range_and_receipt_must_match_actual_request():
    event = protected_input()
    required = event["context_manifest"]["required"][0]
    delivered = event["context_manifest"]["delivered"][0]
    required.update(text_range=[0, 4], receipt_refs=["receipt-1"])
    delivered.update(text_range=[0, 4], receipt_refs=["receipt-1"],
        text_excerpt_digest=sha256(b"abcd").hexdigest())
    body = __import__("json").loads(event["input_payload"]["messages"][0]["content"])
    body["evidence"][0].update(receipt_refs=["receipt-1"],
                               text_excerpt={"start": 0, "end": 4, "text": "abcd"})
    body["receipts"] = {"receipt-1": {"receipt_id": "receipt-1", "evidence_ids": ["ev1"]}}
    event["input_payload"]["messages"][0]["content"] = __import__("json").dumps(body)
    assert score_contracts((run((event,)),)).protected_requests.numerator == 1
    body["evidence"][0]["text_excerpt"]["text"] = "wxyz"
    event["input_payload"]["messages"][0]["content"] = __import__("json").dumps(body)
    assert score_contracts((run((event,)),)).protected_requests.numerator == 0
    body["evidence"][0]["text_excerpt"]["text"] = "abcd"
    body["evidence"][0]["receipt_refs"] = []
    event["input_payload"]["messages"][0]["content"] = __import__("json").dumps(body)
    assert score_contracts((run((event,)),)).protected_requests.numerator == 0


def test_authorization_audit_checks_window_and_both_trace_endpoints():
    window = {"start": "2023-11-14T22:13:20Z", "end": "2023-11-14T22:15:20Z"}
    outside = {"kind": "check", "next_check": {"name": "query_traces", "arguments": {
        "service": "edge", "window_start": "2023-11-14T22:12:20Z",
        "window_end": "2023-11-14T22:14:20Z"}}, "result": {"status": "ok"}}
    pair = {"kind": "check", "next_check": {"name": "query_trace_pairs", "arguments": {
        "caller": "edge", "callee": "other", "window_start": window["start"],
        "window_end": window["end"]}}, "result": {"status": "ok"}}
    artifact = run((outside, pair), allowed_tools=("query_traces", "query_trace_pairs"),
                   authorized_window=window, tool_attempts=2)
    assert score_contracts((artifact,)).unauthorized_executions == 2
    unknown = run((outside,), tool_attempts=1)
    report = score_contracts((unknown,))
    assert report.unverified_scopes == 1
    assert report.runs[0].passed is False


def test_reread_delivery_requires_the_actual_requested_fields_not_only_same_id():
    event = protected_input()
    artifact = run(({"kind": "check", "next_check": {"name": "read_evidence",
        "arguments": {"evidence_id": "ev1", "field_paths": ["content.message"]}},
        "result": {"status": "ok", "evidence_ids": ["ev1"],
                   "actual_field_paths": ["content.message"]}}, event), tool_attempts=1)
    report = score_contracts((artifact,))
    assert report.reread_delivery.numerator == 0
    assert report.reread_delivery.denominator == 1
    assert report.silent_losses == 1


def test_receipt_body_must_be_delivered_and_equal_to_frozen_receipt():
    event = protected_input()
    for item in (event["context_manifest"]["required"][0], event["context_manifest"]["delivered"][0]):
        item["receipt_refs"] = ["receipt-1"]
    body = json.loads(event["input_payload"]["messages"][0]["content"])
    body["evidence"][0]["receipt_refs"] = ["receipt-1"]
    event["input_payload"]["messages"][0]["content"] = json.dumps(body)
    assert score_contracts((run((event,)),)).protected_requests.numerator == 0
    body["receipts"] = {"receipt-1": {"receipt_id": "receipt-1", "evidence_ids": ["ev1"]}}
    event["input_payload"]["messages"][0]["content"] = json.dumps(body)
    assert score_contracts((run((event,)),)).protected_requests.numerator == 1
    body["receipts"]["receipt-1"]["status"] = "fabricated_complete"
    event["input_payload"]["messages"][0]["content"] = json.dumps(body)
    assert score_contracts((run((event,)),)).protected_requests.numerator == 0


def test_db_diagnostic_service_and_window_cannot_be_omitted_from_authorization_audit():
    artifact = run(({"kind": "check", "next_check": {"name": "get_db_diagnostics",
        "arguments": {}}, "result": {"status": "ok"}},),
        allowed_tools=("get_db_diagnostics",), tool_attempts=1)
    assert score_contracts((artifact,)).unauthorized_executions == 1


def test_blocked_request_without_reread_is_counted_with_explicit_reason():
    artifact = run(({"kind": "context_blocked", "stop_reason": "context_protection_unsatisfied"},),
                   stop_reason="context_protection_unsatisfied")
    report = score_contracts((artifact,))
    assert report.blocked_requests == 1
    assert report.blocked_reasons == {"context_protection_unsatisfied": 1}
