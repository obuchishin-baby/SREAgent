"""Version 4 workflow events use lossless deltas inside the existing event store."""

from copy import deepcopy
from hashlib import sha256
import json


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return sha256(_encode(value).encode("utf-8")).hexdigest()


def _input_digest(payload):
    return _digest([payload["messages"], payload["schemas"]])


def _message_patch(previous, current, index):
    if previous == current:
        return {"copy": index}
    old, new = previous.get("content"), current.get("content")
    if isinstance(old, str) and isinstance(new, str):
        prefix = 0
        while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
            prefix += 1
        suffix = 0
        while (suffix < min(len(old), len(new)) - prefix
               and old[len(old) - suffix - 1] == new[len(new) - suffix - 1]):
            suffix += 1
        patch = {"base": index, "prefix": prefix, "suffix": suffix,
                 "text": new[prefix:len(new) - suffix if suffix else None],
                 "metadata": {key: value for key, value in current.items() if key != "content"}}
        if len(_encode(patch)) < len(_encode({"value": current})):
            return patch
    return {"value": current}


class WorkflowEventEncoder:
    """One encoder per run; callers use this only for the explicit business profile."""

    def __init__(self):
        self._previous_input = None
        self._previous_state = None
        self._hypotheses = []

    def encode(self, event):
        saved = deepcopy(event)
        saved["event_schema_version"] = 4
        if event.get("kind") == "hypothesis":
            hypotheses = event.get("hypotheses") or []
            if hypotheses[:len(self._hypotheses)] == self._hypotheses:
                saved["hypotheses"] = hypotheses[len(self._hypotheses):]
                saved["hypotheses_mode"] = "append"
                saved["hypotheses_base_count"] = len(self._hypotheses)
                saved["hypotheses_base_digest"] = _digest(self._hypotheses)
            self._hypotheses = deepcopy(hypotheses)
        state = (event.get("review") or {}).get("state") if event.get("kind") == "workflow_state" else None
        if state is not None:
            saved["workflow_state_ref"] = _digest(state)
            if self._previous_state is not None:
                previous = self._previous_state
                saved["workflow_state_delta"] = {
                    "base_ref": _digest(previous),
                    "set": {key: value for key, value in state.items() if previous.get(key) != value},
                    "remove": [key for key in previous if key not in state]}
                saved["review"].pop("state")
            self._previous_state = deepcopy(state)
        payload = event.get("input_payload") if event.get("kind") == "model_input" else None
        if payload is not None:
            if self._previous_input is not None:
                request_id, previous = self._previous_input
                delta = {"base_request_id": request_id, "base_payload_digest": _input_digest(previous),
                    "messages": [_message_patch(previous["messages"][index], message, index)
                        if index < len(previous["messages"]) else {"value": message}
                        for index, message in enumerate(payload["messages"])]}
                if previous["schemas"] != payload["schemas"]:
                    delta["schemas"] = payload["schemas"]
                if len(_encode(delta)) < len(_encode(payload)):
                    saved.pop("input_payload")
                    saved["input_payload_delta"] = delta
            self._previous_input = (event["request_id"], deepcopy(payload))
        return saved


def _expand_message(patch, messages):
    if "value" in patch:
        return deepcopy(patch["value"])
    index = patch.get("copy", patch.get("base"))
    if type(index) is not int or not 0 <= index < len(messages):
        raise ValueError("invalid input message base index")
    if "copy" in patch:
        return deepcopy(messages[index])
    content = messages[index].get("content")
    prefix, suffix, text = patch.get("prefix"), patch.get("suffix"), patch.get("text")
    if (not isinstance(content, str) or not isinstance(text, str)
            or type(prefix) is not int or type(suffix) is not int
            or prefix < 0 or suffix < 0 or prefix + suffix > len(content)
            or not isinstance(patch.get("metadata"), dict)):
        raise ValueError("invalid input content delta")
    return {**patch["metadata"], "content": content[:prefix] + text + (content[-suffix:] if suffix else "")}


def expand_workflow_events(events):
    """Expand saved deltas without executing tools, models, or external reads."""
    inputs, states, hypotheses, expanded = {}, {}, [], []
    for original in events:
        event = deepcopy(original)
        if "input_payload_delta" in event:
            delta = event.pop("input_payload_delta")
            previous = inputs.get(delta["base_request_id"])
            if previous is None:
                raise ValueError("model input delta base is missing")
            if _input_digest(previous) != delta["base_payload_digest"]:
                raise ValueError("model input delta base digest mismatch")
            event["input_payload"] = {"messages": [_expand_message(patch, previous["messages"])
                for patch in delta["messages"]], "schemas": deepcopy(delta.get("schemas", previous["schemas"]))}
        if event.get("kind") == "model_input" and event.get("input_payload") is not None:
            payload = event["input_payload"]
            if event.get("payload_digest") and _input_digest(payload) != event["payload_digest"]:
                raise ValueError("model input payload digest mismatch")
            if isinstance(event.get("request_id"), str):
                inputs[event["request_id"]] = payload
        if event.get("hypotheses_mode") == "append":
            if (event.pop("hypotheses_base_count", None) != len(hypotheses)
                    or event.pop("hypotheses_base_digest", None) != _digest(hypotheses)):
                raise ValueError("candidate history delta base mismatch")
            hypotheses.extend(event.get("hypotheses") or [])
            event["hypotheses"] = deepcopy(hypotheses)
            event.pop("hypotheses_mode")
        elif event.get("kind") == "hypothesis":
            hypotheses = deepcopy(event.get("hypotheses") or [])
        if "workflow_state_delta" in event:
            delta = event.pop("workflow_state_delta")
            previous = states.get(delta["base_ref"])
            if previous is None:
                raise ValueError("workflow state delta base is missing")
            state = {key: value for key, value in previous.items() if key not in delta["remove"]}
            state.update(delta["set"])
            event["review"]["state"] = state
        if event.get("kind") == "workflow_state":
            state = event["review"]["state"]
            if event.get("workflow_state_ref") and _digest(state) != event["workflow_state_ref"]:
                raise ValueError("workflow state digest mismatch")
            states[_digest(state)] = state
        expanded.append(event)
    return expanded


def rebuild_workflow_state(events):
    states = [event["review"]["state"] for event in expand_workflow_events(events)
              if event.get("kind") == "workflow_state"]
    return states[-1] if states else "not_recorded"
