"""Bounded rereads stay pending until their fields enter a successful request."""

import json

import pytest

from test_external_validation import external_case

from sre_agent.agent.budget import BudgetStop, RunBudget
from sre_agent.agent.model import ModelError
from sre_agent.agent.runner import InvestigationRunner, Phase, _has_new_evidence_information
from sre_agent.domain.models import Candidate, SourceRecord, ToolResult
from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.read_evidence import EvidenceQuery, read_evidence


def _log_case():
    scope, ledger, trace, _ = external_case()
    message = "连接已释放" * 600
    log = SourceRecord(source_record_id="log", entity="app",
        event_time=trace.records[-1].event_time, original_location="logs.jsonl",
        content={"event": "return", "connection_id": "c7", "message": message})
    result = ToolResult(status="ok", source="snapshot:external-999:logs",
        query_window=trace.query_window, coverage=trace.coverage, records=(log,))
    ref, = ledger.add_result(scope, result)
    return scope, ledger, ref, message


def test_bounded_utf8_read_reports_actual_range_and_rejects_foreign_reference():
    scope, ledger, ref, message = _log_case()
    result = read_evidence(ledger, scope, EvidenceQuery(evidence_id=ref,
        field_paths=("content.message",), max_bytes=14))
    assert result.status == "ok" and result.truncated
    assert result.actual_text_range == (0, len(result.records[0].content["message"].encode("utf-8")))
    assert result.remaining_text_range[0] == result.actual_text_range[1]
    assert result.remaining_text_range[1] == len(message.encode("utf-8"))
    assert result.records[0].content["message"] == "连接已释"
    assert read_evidence(ledger, scope, EvidenceQuery(evidence_id="foreign")).status == "rejected"


def test_new_fields_on_same_evidence_id_count_as_new_information():
    scope, ledger, ref, _ = _log_case()
    first = read_evidence(ledger, scope, EvidenceQuery(evidence_id=ref,
        field_paths=("content.event",), max_bytes=100))
    second = read_evidence(ledger, scope, EvidenceQuery(evidence_id=ref,
        field_paths=("content.connection_id",), max_bytes=100))
    assert _has_new_evidence_information((first,), second)


def test_failed_request_keeps_pending_and_next_success_sends_literal_fields():
    scope, ledger, ref, _ = _log_case()

    class Tools:
        attempts = 0
        def schemas(self):
            return []
        def dispatch(self, name, arguments):
            self.attempts += 1
            return read_evidence(ledger, scope, EvidenceQuery.model_validate(arguments))

    class Model:
        def __init__(self):
            self.messages = []
        def generate(self, messages, schemas, max_tokens):
            self.messages.append(messages)
            if len(self.messages) == 1:
                raise ModelError("temporary failure", usage=TokenUsage(input_tokens=10, output_tokens=1))
            return GenerationResponse(output=Candidate(root_cause_entity="app", granularity="entity",
                status="insufficient_evidence"), usage=TokenUsage(input_tokens=50, output_tokens=10))

    model = Model()
    runner = InvestigationRunner(scope, Tools(), model, lambda *args: None,
        protected_context=True, evidence_ledger=ledger, record_model_inputs=True)
    runner.budget = RunBudget(scope.budget)
    runner.phase = Phase.VERIFY
    check = ToolAction(name="read_evidence", arguments={"evidence_id": ref,
        "field_paths": ["content.message"], "max_bytes": 64})
    runner._collect(check, "inspect original log")
    assert runner.pending_deliveries
    with pytest.raises(ModelError):
        runner._generate(allow_tools=False)
    assert runner.pending_deliveries
    assert any(event.kind == "model_failure" and event.request_id and
               event.stop_reason == "transport_error" for event in runner.events)
    runner._generate(allow_tools=False)
    assert not runner.pending_deliveries
    payload = json.loads(model.messages[-1][1]["content"])
    assert any(item["text_excerpt"]["text"].startswith("连接已释放")
               for item in payload["evidence"] if "text_excerpt" in item)
    assert all("content.message" not in item["fields"] for item in payload["evidence"])


def test_no_model_budget_marks_pending_delivery_unsatisfied():
    scope, ledger, ref, _ = _log_case()
    class Tools:
        attempts = 0
        def schemas(self):
            return []
        def dispatch(self, name, arguments):
            self.attempts += 1
            return read_evidence(ledger, scope, EvidenceQuery.model_validate(arguments))
    class Model:
        def generate(self, messages, schemas, max_tokens):
            raise AssertionError("model must not be called")
    scope = scope.model_copy(update={"budget": scope.budget.model_copy(update={"generation_requests": 1})})
    runner = InvestigationRunner(scope, Tools(), Model(), lambda *args: None,
        protected_context=True, evidence_ledger=ledger)
    runner.budget = RunBudget(scope.budget)
    runner.phase = Phase.VERIFY
    runner._collect(ToolAction(name="read_evidence", arguments={"evidence_id": ref,
        "field_paths": ["content.event"]}), "read event")
    from sre_agent.agent.model import ModelAttempt
    runner.model._attempts.append(ModelAttempt("ok", TokenUsage(input_tokens=1, output_tokens=1), "simulated", None))
    with pytest.raises(BudgetStop):
        runner._generate(allow_tools=False)
    assert any(event.kind == "delivery_unsatisfied" for event in runner.events)
    assert runner.pending_deliveries
