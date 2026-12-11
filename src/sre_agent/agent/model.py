import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pydantic import JsonValue, ValidationError

from sre_agent.domain.models import Candidate, Granularity
from sre_agent.domain.ports import GenerationPort, GenerationResponse, TokenUsage, ToolAction


DEEPSEEK_ENDPOINT = "https://api.deepseek.com/chat/completions"
CANDIDATE_TOOL = "submit_candidate"
STEP_TOOL = "investigation_step"
PROMPT_VERSION = "m0-v6"
REPAIR_MESSAGE = "The previous output did not match the tool protocol. Return exactly one valid function call."
REPAIR_ADVICE = {
    "invalid_candidate_entity": "Use exactly one identifier from allowed_services for root_cause_entity. Put pool or request identifiers in rationale.",
    "invalid_candidate_indicator": "Use an observed metric signal for indicator, not a log event. Omit indicator when it is unknown.",
    "missing_tool_call": "Use a native function call, not prose or a JSON block.",
    "multiple_tool_calls": "Do not call multiple tools. Select only the next most useful check.",
    "invalid_arguments_json": "Supply a single JSON object as the function arguments.",
    "invalid_candidate_schema": "Use the schema field names and arrays for evidence IDs and gaps. Omit mechanism when it is unknown; do not invent a placeholder mechanism.",
    "candidate_required": "Call submit_candidate, not a data collection tool.",
    "decision_required": "Call investigation_step, with the requested action inside decision.",
    "invalid_decision_schema": "Supply one decision object with name and arguments, not a list.",
    "truncated_output": "Keep the argument object compact and complete.",
}
Message = dict[str, JsonValue]
Transport = Callable[[Request, float], object]


class ModelError(RuntimeError):
    status = "transport_error"

    def __init__(
        self, message: str, *, usage: TokenUsage | None = None, response_id: str | None = None,
    ):
        super().__init__(message)
        self.usage = usage
        self.response_id = response_id


class ModelTimeout(ModelError):
    status = "timeout"


class ModelProtocolError(ModelError):
    status = "protocol_error"

    def __init__(self, message: str, *, issue: str | None = None, **details):
        super().__init__(message, **details)
        self.issue = issue


class ModelBudgetExhausted(ModelError):
    status = "budget_exhausted"


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send_json(request: Request, timeout: float) -> object:
    with build_opener(RejectRedirects()).open(request, timeout=timeout) as response:
        return json.load(response)


@dataclass(frozen=True)
class DeepSeekConfig:
    model: str
    api_key: str = field(repr=False)
    timeout_seconds: float = 30
    output_token_limit: int = 1500
    propagation: bool = False

    def __post_init__(self):
        if not self.model.strip() or not self.api_key.strip() or self.timeout_seconds <= 0 or self.output_token_limit <= 0:
            raise ValueError("DeepSeek requires a model, an API key, and positive limits")

    @classmethod
    def from_env(cls) -> "DeepSeekConfig":
        if os.getenv("SRE_MODEL_PROVIDER", "deepseek").strip().lower() != "deepseek":
            raise ValueError("the runtime adapter requires SRE_MODEL_PROVIDER=deepseek")
        base_url = os.getenv("SRE_MODEL_BASE_URL", "").strip().rstrip("/")
        if base_url and base_url not in {"https://api.deepseek.com", "https://api.deepseek.com/beta"}:
            raise ValueError("the runtime adapter requires the official DeepSeek API")
        return cls(os.getenv("SRE_MODEL", "").strip(), os.getenv("SRE_MODEL_API_KEY", "").strip())


def reported_usage(payload: dict) -> TokenUsage | None:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    input_tokens, output_tokens = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if any(type(value) is not int or value < 0 for value in (input_tokens, output_tokens)):
        return None
    return TokenUsage(input_tokens=input_tokens, output_tokens=output_tokens)


def _schema_payload(schema):
    """Remove display titles from schema nodes, preserving properties and literal values."""
    if not isinstance(schema, dict):
        return schema
    result = {}
    for key, value in schema.items():
        if key == 'title':
            continue
        if key in {'properties', '$defs', 'definitions', 'patternProperties', 'dependentSchemas'} and isinstance(value, dict):
            value = {name: _schema_payload(child) for name, child in value.items()}
        elif key in {'anyOf', 'oneOf', 'allOf', 'prefixItems'} and isinstance(value, list):
            value = [_schema_payload(child) for child in value]
        elif key in {'items', 'additionalProperties', 'contains', 'not', 'if', 'then', 'else', 'propertyNames'}:
            value = _schema_payload(value)
        result[key] = value
    return result


def candidate_tool_schema(*, propagation=False, allowed_services=None, allowed_indicators=None) -> Message:
    schema = Candidate.model_json_schema()
    schema["properties"].pop("granularity")
    schema["required"].remove("granularity")
    schema["$defs"].pop("Granularity")
    if allowed_services is not None:
        schema["properties"]["root_cause_entity"]["enum"] = list(allowed_services)
    if allowed_indicators is not None:
        indicator = schema["properties"]["indicator"]
        choices = [{**indicator["anyOf"][0], "enum": list(allowed_indicators)}] if allowed_indicators else []
        indicator["anyOf"] = [*choices, {"type": "null"}]
    if not propagation:
        schema["properties"].pop("propagation_edges")
        schema["$defs"].pop("PropagationEdge")
    return {"type": "function", "function": {
        "name": CANDIDATE_TOOL,
        "description": "Submit an evidence-grounded candidate or declare insufficient evidence.",
        "parameters": _schema_payload(schema),
    }}


def _context_state(messages):
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        try:
            state = json.loads(message.get("content", ""))
        except (TypeError, ValueError):
            continue
        services = state.get("allowed_services") if isinstance(state, dict) else None
        if isinstance(services, list) and services and all(isinstance(s, str) and s.strip() for s in services):
            return state
    return None


def allowed_services_from_messages(messages):
    state = _context_state(messages)
    return tuple(sorted(set(state["allowed_services"]))) if state is not None else None


def observed_metric_signals_from_messages(messages):
    state = _context_state(messages)
    if state is None:
        return None
    signals = set()
    for observation in state.get("observations", []):
        if not isinstance(observation, dict) or not str(observation.get("source", "")).endswith(":metrics"):
            continue
        signals.update(signal for signal in observation.get("metric_signals", []) if isinstance(signal, str))
        for record in observation.get("records", []):
            signal = record.get("content", {}).get("signal")
            if isinstance(signal, str) and signal.strip():
                signals.add(signal)
    receipts = state.get("receipts", {})
    for item in state.get("evidence", ()):
        if not isinstance(item, dict) or not str(item.get("source", "")).endswith(":metrics"):
            continue
        refs = item.get("receipt_refs", ())
        if not refs or not all(isinstance(receipts.get(ref), dict)
                and receipts[ref].get("source") == item["source"]
                and item.get("evidence_id") in receipts[ref].get("evidence_ids", ()) for ref in refs):
            continue
        signal = item.get("fields", {}).get("content.signal")
        if isinstance(signal, str) and signal.strip():
            signals.add(signal)
    return tuple(sorted(signals))


def wire_tools(tool_schemas: Sequence[Message], *, propagation=False, allowed_services=None, allowed_indicators=None) -> list[Message]:
    candidate = candidate_tool_schema(propagation=propagation, allowed_services=allowed_services,
                                      allowed_indicators=allowed_indicators)
    if not tool_schemas:
        return [candidate]
    variants = []
    definitions = {}
    for tool in (*tool_schemas, candidate):
        function = tool["function"]
        parameters = _schema_payload(function.get("parameters", {"type": "object"}))
        for key, definition in parameters.pop("$defs", {}).items():
            if key in definitions and definitions[key] != definition:
                raise ValueError("conflicting tool schema definitions")
            definitions[key] = definition
        variants.append({
            "type": "object",
            "description": function.get("description", function["name"]),
            "properties": {"name": {"type": "string", "enum": [function["name"]]}, "arguments": parameters},
            "required": ["name", "arguments"],
            "additionalProperties": False,
        })
    schema = {"type": "object", "properties": {"decision": {"anyOf": variants}},
              "required": ["decision"], "additionalProperties": False}
    if definitions:
        schema["$defs"] = definitions
    return [{"type": "function", "function": {
        "name": STEP_TOOL,
        "description": "Choose one read-only check or submit one investigation candidate.",
        "parameters": schema,
    }}]


def protocol_instruction(allow_tools: bool) -> Message:
    choice = (
        "Call investigation_step with one decision: the next check or submit_candidate if no useful check remains."
        if allow_tools else "Call submit_candidate; data collection is not available in this turn."
    )
    return {"role": "system", "content": (
        f"Return exactly one native function call. Do not return prose or multiple calls. {choice} "
        "Use an allowed service ID. Indicator is a metric, not an event. Omit unknowns. "
        "Use insufficient_evidence when the available observations do not establish a cause. "
        "Write evidence IDs and gaps as arrays of nonempty strings. "
        "Use canonical identifiers such as missing_index or unreturned_connections for mechanisms, not prose."
    )}


class DeepSeekModel:
    def __init__(self, config: DeepSeekConfig, *, transport: Transport = send_json):
        self._config = config
        self._transport = transport

    def wire_input(self, messages: Sequence[Message], tool_schemas: Sequence[Message]):
        return ([protocol_instruction(bool(tool_schemas)), *messages],
            wire_tools(tool_schemas, propagation=self._config.propagation,
                allowed_services=allowed_services_from_messages(messages),
                allowed_indicators=observed_metric_signals_from_messages(messages)))

    def generate(
        self, messages: Sequence[Message], tool_schemas: Sequence[Message], remaining_tokens: int,
    ) -> GenerationResponse:
        return self.generate_bounded(messages, tool_schemas, remaining_tokens, self._config.timeout_seconds)

    def generate_bounded(
        self, messages: Sequence[Message], tool_schemas: Sequence[Message], remaining_tokens: int, timeout: float,
    ) -> GenerationResponse:
        if remaining_tokens <= 0:
            raise ModelBudgetExhausted("model token budget exhausted")
        allowed_services = allowed_services_from_messages(messages)
        allowed_indicators = observed_metric_signals_from_messages(messages)
        wire_messages, wire_schemas = self.wire_input(messages, tool_schemas)
        body = {
            "model": self._config.model,
            "messages": wire_messages,
            "tools": wire_schemas,
            "tool_choice": {
                "type": "function", "function": {"name": STEP_TOOL if tool_schemas else CANDIDATE_TOOL},
            },
            "thinking": {"type": "disabled"},
            "max_tokens": min(remaining_tokens, self._config.output_token_limit),
        }
        request = Request(
            DEEPSEEK_ENDPOINT, data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {self._config.api_key}", "Content-Type": "application/json"},
        )
        try:
            payload = self._transport(request, min(timeout, self._config.timeout_seconds))
        except TimeoutError:
            raise ModelTimeout("model request timed out") from None
        except HTTPError as error:
            raise ModelError(f"model request returned HTTP {error.code}") from None
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise ModelTimeout("model request timed out") from None
            raise ModelError("model request failed") from None
        except OSError:
            raise ModelError("model request failed") from None
        except ValueError:
            raise ModelProtocolError("model returned malformed JSON", issue="invalid_response_json") from None
        return self._parse(payload, allow_tools=bool(tool_schemas), allowed_services=allowed_services,
                           allowed_indicators=allowed_indicators)

    @staticmethod
    def _parse(payload: object, *, allow_tools: bool, allowed_services=None, allowed_indicators=None) -> GenerationResponse:
        if not isinstance(payload, dict):
            raise ModelProtocolError("model response must be an object", issue="invalid_response_shape")
        usage = reported_usage(payload)
        identifier = payload.get("id")
        response_id = identifier if isinstance(identifier, str) and identifier.strip() else None
        def invalid(issue):
            return ModelProtocolError("invalid native function response", issue=issue,
                                      usage=usage, response_id=response_id)

        choices = payload.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise invalid("invalid_response_shape")
        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise invalid("truncated_output")
        message = choice.get("message")
        if not isinstance(message, dict):
            raise invalid("invalid_response_shape")
        calls = message.get("tool_calls")
        if calls is None or calls == []:
            raise invalid("missing_tool_call")
        if not isinstance(calls, list):
            raise invalid("invalid_tool_call")
        if len(calls) != 1:
            raise invalid("multiple_tool_calls")
        call = calls[0]
        function = call.get("function") if isinstance(call, dict) and call.get("type") == "function" else None
        name = function.get("name") if isinstance(function, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise invalid("invalid_tool_call")
        if allow_tools and name != STEP_TOOL:
            raise invalid("decision_required")
        if not allow_tools and name != CANDIDATE_TOOL:
            raise invalid("candidate_required")
        try:
            arguments = json.loads(function.get("arguments"))
        except (TypeError, ValueError):
            raise invalid("invalid_arguments_json") from None
        if not isinstance(arguments, dict):
            raise invalid("invalid_arguments_shape")
        if allow_tools:
            decision = arguments.get("decision")
            if (set(arguments) != {"decision"} or not isinstance(decision, dict)
                    or set(decision) != {"name", "arguments"}
                    or not isinstance(decision["name"], str) or not decision["name"].strip()
                    or not isinstance(decision["arguments"], dict)):
                raise invalid("invalid_decision_schema")
            name, arguments = decision["name"], decision["arguments"]
        if name == CANDIDATE_TOOL and arguments.get("mechanism") in {
            "unknown", "unresolved", "unresolved_no_mechanism_identified",
        }:
            raise invalid("invalid_candidate_schema")
        if name == CANDIDATE_TOOL and "granularity" not in arguments:
            arguments["granularity"] = (
                Granularity.MECHANISM if arguments.get("mechanism")
                else Granularity.INDICATOR if arguments.get("indicator")
                else Granularity.ENTITY
            )
        try:
            output = (Candidate.model_validate(arguments) if name == CANDIDATE_TOOL
                      else ToolAction(name=name, arguments=arguments))
        except ValidationError:
            raise invalid("invalid_candidate_schema" if name == CANDIDATE_TOOL else "invalid_tool_call") from None
        if isinstance(output, Candidate) and allowed_services is not None and output.root_cause_entity not in allowed_services:
            raise invalid("invalid_candidate_entity")
        if (isinstance(output, Candidate) and allowed_indicators is not None
                and output.indicator is not None and output.indicator not in allowed_indicators):
            raise invalid("invalid_candidate_indicator")
        return GenerationResponse(
            output=output, usage=usage, response_id=response_id,
            usage_source="reported" if usage is not None else "unknown",
        )


@dataclass(frozen=True)
class ModelAttempt:
    status: str
    usage: TokenUsage | None
    usage_source: str
    response_id: str | None
    protocol_issue: str | None = None


class RepairingModel:
    def __init__(self, model: GenerationPort):
        self._model = model
        self._repaired = False
        self._attempts: list[ModelAttempt] = []

    def wire_input(self, messages: Sequence[Message], tool_schemas: Sequence[Message]):
        converter = getattr(self._model, "wire_input", None)
        return converter(messages, tool_schemas) if converter else (list(messages), list(tool_schemas))

    @property
    def attempts(self) -> tuple[ModelAttempt, ...]:
        return tuple(self._attempts)

    def generate(
        self, messages: Sequence[Message], tool_schemas: Sequence[Message], remaining_tokens: int,
        *, request_slots: int = 2, authorize=None, on_dispatch=None,
    ) -> GenerationResponse:
        if request_slots <= 0 or remaining_tokens <= 0:
            raise ModelBudgetExhausted("model request or token budget exhausted")
        try:
            return self._attempt(messages, tool_schemas, remaining_tokens, authorize, on_dispatch)
        except ModelProtocolError as error:
            usage = error.usage
            if self._repaired or request_slots < 2 or usage is None:
                raise
            left = remaining_tokens - usage.input_tokens - usage.output_tokens
            if left <= 0:
                raise
            self._repaired = True
            advice = REPAIR_ADVICE.get(error.issue)
            repair: Message = {"role": "user", "content": f"{REPAIR_MESSAGE} {advice}" if advice else REPAIR_MESSAGE}
            return self._attempt([*messages, repair], tool_schemas, left, authorize, on_dispatch)

    def _attempt(self, messages, tool_schemas, remaining_tokens, authorize, on_dispatch):
        allowance = authorize(messages, tool_schemas) if authorize else None
        if on_dispatch is not None:
            on_dispatch(messages, tool_schemas)
        try:
            if allowance is not None and hasattr(self._model, "generate_bounded"):
                result = self._model.generate_bounded(
                    messages, tool_schemas, allowance.output_tokens, allowance.timeout_seconds,
                )
            else:
                tokens = allowance.output_tokens if allowance is not None else remaining_tokens
                result = self._model.generate(messages, tool_schemas, tokens)
        except ModelError as error:
            self._attempts.append(ModelAttempt(
                error.status, error.usage, "reported" if error.usage is not None else "unknown", error.response_id,
                error.issue if isinstance(error, ModelProtocolError) else None,
            ))
            raise
        self._attempts.append(ModelAttempt("ok", result.usage, result.usage_source, result.response_id))
        return result
