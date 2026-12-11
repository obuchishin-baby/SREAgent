"""Model input events can be replayed without running tools or the model."""

from hashlib import sha256
import json

import pytest
from fastapi.encoders import jsonable_encoder

from test_pending_delivery import _log_case

from sre_agent.agent.budget import RunBudget
from sre_agent.agent.context import encode
from sre_agent.agent.runner import InvestigationRunner, Phase
from sre_agent.domain.models import Candidate
from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
from sre_agent.storage.runs import rebuild_model_input
from sre_agent.tools.read_evidence import EvidenceQuery, read_evidence


def test_successful_request_replays_exact_unicode_excerpt_manifest_and_usage():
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
            self.messages = None
            self.schemas = None
        def generate(self, messages, schemas, max_tokens):
            self.messages, self.schemas = list(messages), list(schemas)
            return GenerationResponse(output=Candidate(root_cause_entity="app", granularity="entity",
                status="insufficient_evidence"), usage=TokenUsage(input_tokens=432, output_tokens=12),
                usage_source="reported")
    model = Model()
    runner = InvestigationRunner(scope, Tools(), model, lambda *args: None,
        protected_context=True, evidence_ledger=ledger, record_model_inputs=True)
    runner.budget = RunBudget(scope.budget)
    runner.phase = Phase.VERIFY
    runner._collect(ToolAction(name="read_evidence", arguments={"evidence_id": ref,
        "field_paths": ["content.message"], "max_bytes": 64}), "read log excerpt")
    runner._generate(allow_tools=False)
    events = [jsonable_encoder(event) for event in runner.events]
    sent, schemas, manifest = rebuild_model_input(events,
        [ledger.read(scope, ref).model_dump(mode="json")],
        next(event["request_id"] for event in events if event["kind"] == "model_input"))
    assert sent == model.messages and schemas == model.schemas
    assert manifest.delivered[0].text_range is not None
    assert "连接已释放" in sent[1]["content"]
    request = next(event for event in events if event["kind"] == "model_input")
    assert request["payload_digest"] == sha256(encode([sent, schemas]).encode()).hexdigest()
    usage = next(event for event in events if event["kind"] == "model_usage")
    assert usage["request_id"] == request["request_id"]
    assert usage["provider_usage"] == {"input_tokens": 432, "output_tokens": 12}
    assert request["input_estimate_components"] != usage["provider_usage"]


def test_old_event_without_payload_is_not_recorded_and_never_fabricated():
    assert rebuild_model_input([{"kind": "model_input", "input_digest": "old"}], [], "old") == (
        [], [], "not_recorded")


def test_tampered_payload_digest_is_rejected():
    event = {"kind": "model_input", "request_id": "r1", "payload_digest": "0" * 64,
             "input_payload": {"messages": [{"role": "user", "content": "hello"}], "schemas": []},
             "context_manifest": {"analysis_revision": {"evidence_revision": "e",
                 "claim_revision": "c", "policy_version": "p"}, "estimator_version": "v"}}
    with pytest.raises(ValueError, match="digest"):
        rebuild_model_input([event], [], "r1")


def test_deepseek_input_event_replays_actual_wire_messages_and_tools():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel
    scope, ledger, ref, _ = _log_case()
    sent = []
    def transport(request, timeout):
        sent.append(json.loads(request.data))
        return {"choices": [{"message": {"tool_calls": [{"type": "function",
            "function": {"name": "submit_candidate", "arguments": json.dumps({
                "root_cause_entity": "app", "status": "insufficient_evidence"})}}]}}]}
    class Tools:
        attempts = 0
        def schemas(self):
            return []
        def dispatch(self, name, arguments):
            self.attempts += 1
            return read_evidence(ledger, scope, EvidenceQuery.model_validate(arguments))
    runner = InvestigationRunner(scope, Tools(),
        DeepSeekModel(DeepSeekConfig("test", "fake"), transport=transport),
        lambda *args: None, protected_context=True, evidence_ledger=ledger,
        record_model_inputs=True)
    runner.budget = RunBudget(scope.budget)
    runner.phase = Phase.VERIFY
    runner._collect(ToolAction(name="read_evidence", arguments={"evidence_id": ref,
        "field_paths": ["content.message"], "max_bytes": 64}), "read excerpt")
    runner._generate(allow_tools=False)
    event = next(item for item in runner.events if item.kind == "model_input")
    assert event.input_payload["messages"] == sent[0]["messages"]
    assert event.input_payload["schemas"] == sent[0]["tools"]
