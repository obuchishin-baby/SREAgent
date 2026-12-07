import json
import os
from importlib.util import find_spec
from pathlib import Path
from urllib.error import URLError

import pytest


MESSAGES = [{"role": "user", "content": "Inspect the database pool."}]
TOOLS = [{"type": "function", "function": {"name": "query_metrics", "parameters": {"type": "object"}}}]


def wire_reply(name="query_metrics", arguments='{"service":"database"}', *, usage=True):
    reply = {
        "id": "sample-response",
        "choices": [{"message": {
            "tool_calls": [{"type": "function", "function": {"name": name, "arguments": arguments}}],
            "reasoning_content": "do not save this field",
        }}],
    }
    if usage:
        reply["usage"] = {"prompt_tokens": 10, "completion_tokens": 4}
    return reply


def decision_reply(name="query_metrics", arguments=None):
    return wire_reply("investigation_step", json.dumps({
        "decision": {"name": name, "arguments": {"service": "database"} if arguments is None else arguments},
    }))


def test_model_adapter_modules_exist():
    assert find_spec("sre_agent.agent") is not None, "agent model adapters are not implemented"


def test_deepseek_maps_native_tools_using_frozen_configuration(monkeypatch):
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel

    monkeypatch.setenv("SRE_MODEL", "deepseek-flash")
    monkeypatch.setenv("SRE_MODEL_API_KEY", "fake-key")
    config = DeepSeekConfig.from_env()
    monkeypatch.setenv("SRE_MODEL", "changed")
    monkeypatch.setenv("SRE_MODEL_API_KEY", "changed")

    def transport(request, timeout):
        assert request.full_url == "https://api.deepseek.com/chat/completions"
        assert request.get_header("Authorization") == "Bearer fake-key"
        assert timeout == 30
        body = json.loads(request.data)
        assert body["model"] == "deepseek-flash"
        assert body["max_tokens"] == 500
        assert body["thinking"] == {"type": "disabled"}
        assert body["tool_choice"] == {"type": "function", "function": {"name": "investigation_step"}}
        function, = [tool["function"] for tool in body["tools"]]
        assert function["name"] == "investigation_step"
        schema = function["parameters"]
        variants = schema["properties"]["decision"]["anyOf"]
        assert [variant["properties"]["name"]["enum"] for variant in variants] == [
            ["query_metrics"], ["submit_candidate"],
        ]
        assert "granularity" not in variants[1]["properties"]["arguments"]["properties"]
        assert "DiagnosisStatus" in schema["$defs"]
        return decision_reply()

    result = DeepSeekModel(config, transport=transport).generate(MESSAGES, TOOLS, 500)
    assert result.output.name == "query_metrics"
    assert result.output.arguments == {"service": "database"}
    assert result.usage.input_tokens == 10
    assert result.usage_source == "reported"
    assert result.response_id == "sample-response"
    assert "do not save" not in result.model_dump_json()
    assert "fake-key" not in repr(config)


def test_candidate_is_structured_and_missing_usage_stays_null():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel

    def transport(request, timeout):
        body = json.loads(request.data)
        assert body["tool_choice"]["function"]["name"] == "submit_candidate"
        return wire_reply("submit_candidate", json.dumps({
            "root_cause_entity": "database",
            "status": "insufficient_evidence", "gaps": ["need metrics"],
        }), usage=False)

    result = DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=transport).generate(MESSAGES, [], 400)
    assert result.output.root_cause_entity == "database"
    assert result.output.granularity == "entity"
    assert result.usage is None
    assert result.usage_source == "unknown"


@pytest.mark.parametrize(("fields", "granularity"), [
    ({"indicator": "pool_wait"}, "indicator"),
    ({"indicator": "pool_wait", "mechanism": "unreturned_connections"}, "mechanism"),
])
def test_dynamic_candidate_derives_granularity_from_diagnosis_fields(fields, granularity):
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel

    reply = decision_reply("submit_candidate", {
        "root_cause_entity": "database", "status": "insufficient_evidence", **fields,
    })
    model = DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=lambda *_: reply)

    assert model.generate(MESSAGES, TOOLS, 400).output.granularity == granularity


def test_repair_is_once_per_investigation_and_consumes_usage():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, ModelProtocolError, RepairingModel

    replies = iter([wire_reply("investigation_step", "not json"), decision_reply(),
                    wire_reply("investigation_step", "again bad")])
    budgets = []

    def transport(request, timeout):
        body = json.loads(request.data)
        budgets.append(body["max_tokens"])
        if len(budgets) == 2:
            assert "previous" in body["messages"][-1]["content"].lower()
            assert "not json" not in json.dumps(body)
        return next(replies)

    model = RepairingModel(DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=transport))
    assert model.generate(MESSAGES, TOOLS, 100).output.name == "query_metrics"
    assert budgets == [100, 86]
    assert [attempt.status for attempt in model.attempts] == ["protocol_error", "ok"]
    assert model.attempts[0].usage.output_tokens == 4
    with pytest.raises(ModelProtocolError):
        model.generate(MESSAGES, TOOLS, 100)
    assert len(budgets) == 3


def test_repair_cannot_exceed_available_request_slots():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, ModelProtocolError, RepairingModel

    calls = []

    def transport(request, timeout):
        calls.append(request)
        return wire_reply("investigation_step", "invalid")

    model = RepairingModel(DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=transport))
    with pytest.raises(ModelProtocolError):
        model.generate(MESSAGES, TOOLS, 100, request_slots=1)
    assert len(calls) == 1


@pytest.mark.parametrize(("variant", "expected"), [
    ("empty", "missing_tool_call"),
    ("multiple", "multiple_tool_calls"),
    ("bad_json", "invalid_arguments_json"),
    ("bad_candidate", "invalid_candidate_schema"),
    ("truncated", "truncated_output"),
])
def test_protocol_failure_records_safe_category_and_usage(variant, expected):
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, ModelProtocolError, RepairingModel

    reply = decision_reply()
    choice = reply["choices"][0]
    message = choice["message"]
    if variant == "empty":
        message["tool_calls"] = None
    elif variant == "multiple":
        message["tool_calls"] *= 2
    elif variant == "bad_json":
        message["tool_calls"][0]["function"]["arguments"] = "private malformed text"
    elif variant == "bad_candidate":
        choice["message"]["tool_calls"] = decision_reply("submit_candidate", {
            "root_cause_entity": "private database", "granularity": "mechanism", "status": "supported",
        })["choices"][0]["message"]["tool_calls"]
    else:
        choice["finish_reason"] = "length"

    adapter = DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=lambda *_: reply)
    model = RepairingModel(adapter)
    with pytest.raises(ModelProtocolError) as raised:
        model.generate(MESSAGES, TOOLS, 500, request_slots=1)
    attempt, = model.attempts
    assert attempt.protocol_issue == expected
    assert attempt.usage.input_tokens == 10 and attempt.response_id == "sample-response"
    assert "private" not in str(raised.value)
    assert "do not save" not in repr(attempt)


def test_duplicate_tool_calls_get_one_targeted_repair_without_executing_either():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, RepairingModel

    duplicate = decision_reply()
    duplicate["choices"][0]["message"]["tool_calls"] *= 2
    replies = iter([duplicate, decision_reply()])
    messages = []

    def transport(request, timeout):
        messages.append(json.loads(request.data)["messages"])
        return next(replies)

    model = RepairingModel(DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=transport))
    assert model.generate(MESSAGES, TOOLS, 500).output.name == "query_metrics"
    assert "exactly one" in messages[0][0]["content"].lower()
    assert "multiple" in messages[1][-1]["content"].lower()
    assert [attempt.protocol_issue for attempt in model.attempts] == ["multiple_tool_calls", None]


def test_forced_candidate_phase_rejects_an_unexpected_tool_with_diagnostic():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, ModelProtocolError, RepairingModel

    adapter = DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=lambda *_: wire_reply())
    model = RepairingModel(adapter)
    with pytest.raises(ModelProtocolError):
        model.generate(MESSAGES, [], 500, request_slots=1)
    assert model.attempts[0].protocol_issue == "candidate_required"


def test_dynamic_entrypoint_cannot_be_bypassed_by_a_direct_tool_call():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, ModelProtocolError, RepairingModel

    adapter = DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=lambda *_: wire_reply())
    model = RepairingModel(adapter)
    with pytest.raises(ModelProtocolError):
        model.generate(MESSAGES, TOOLS, 500, request_slots=1)
    assert model.attempts[0].protocol_issue == "decision_required"


def test_dynamic_entrypoint_rejects_batches_inside_the_envelope():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, ModelProtocolError, RepairingModel

    reply = wire_reply("investigation_step", '{"decision":[{"name":"query_metrics","arguments":{}}]}')
    adapter = DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=lambda *_: reply)
    model = RepairingModel(adapter)
    with pytest.raises(ModelProtocolError):
        model.generate(MESSAGES, TOOLS, 500, request_slots=1)
    assert model.attempts[0].protocol_issue == "invalid_decision_schema"


@pytest.mark.parametrize("timeout_error", [TimeoutError(), URLError(TimeoutError())])
def test_timeout_does_not_trigger_protocol_repair(timeout_error):
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, ModelTimeout, RepairingModel

    def transport(request, timeout):
        raise timeout_error

    model = RepairingModel(DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=transport))
    with pytest.raises(ModelTimeout):
        model.generate(MESSAGES, TOOLS, 100)
    assert [attempt.status for attempt in model.attempts] == ["timeout"]


def test_scripted_usage_cannot_be_reported_as_provider_measurement():
    from sre_agent.agent.scripted import ScriptedModel
    from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction

    model = ScriptedModel([GenerationResponse(
        output=ToolAction(name="query_metrics", arguments={}),
        usage=TokenUsage(input_tokens=10, output_tokens=4), usage_source="reported",
    )])
    result = model.generate(MESSAGES, TOOLS, 100)
    assert result.usage_source == "simulated"
    assert model.remaining == 0


@pytest.mark.live
def test_live_deepseek_adapter():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel

    if (os.getenv("SRE_MODEL_PROVIDER") != "deepseek"
            or not os.getenv("SRE_MODEL_API_KEY") or not os.getenv("SRE_MODEL")):
        pytest.skip("requires explicit DeepSeek provider, key, and model selection")
    config = DeepSeekConfig.from_env()
    messages = [{"role": "user", "content": (
        "Call submit_candidate with root_cause_entity database, granularity entity, "
        "and status insufficient_evidence. There is no incident evidence."
    )}]
    result = DeepSeekModel(config).generate(messages, [], 500)
    assert result.output.root_cause_entity == "database"
    assert result.response_id and result.usage_source == "reported"
    output = Path("artifacts/m0/task-3.1-live.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        "provider": "deepseek", "model": config.model, "response": result.model_dump(mode="json"),
    }, indent=2) + "\n", encoding="utf-8")
