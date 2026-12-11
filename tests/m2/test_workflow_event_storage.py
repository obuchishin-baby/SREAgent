"""Compact workflow events retain exact input and state replay."""

from copy import deepcopy
from hashlib import sha256
import json

import pytest
from fastapi.encoders import jsonable_encoder

from test_workflow_end_to_end import scenario

from sre_agent.agent.context import encode
from sre_agent.storage.workflow_events import (
    WorkflowEventEncoder, expand_workflow_events, rebuild_workflow_state,
)


def input_event(request_id, text):
    payload = {"messages": [{"role": "system", "content": "rules " * 1000},
        {"role": "user", "content": text}], "schemas": [{"large": "schema " * 500}]}
    return {"kind": "model_input", "request_id": request_id,
        "payload_digest": sha256(encode([payload["messages"], payload["schemas"]]).encode()).hexdigest(),
        "input_payload": payload}


def test_repeated_body_delta_is_smaller_and_replays_exact_unicode_and_schemas():
    first = input_event("r1", "前文" * 1000 + "old" + "后文" * 1000)
    second = input_event("r2", "前文" * 1000 + "new" + "后文" * 1000)
    encoder = WorkflowEventEncoder()
    saved = [encoder.encode(event) for event in (first, second)]
    assert saved[1]["event_schema_version"] == 4
    assert "input_payload" not in saved[1]
    assert saved[1]["input_payload_delta"]["base_request_id"] == "r1"
    assert len(encode(saved[1]).encode()) < len(encode(second).encode()) / 4
    replayed = expand_workflow_events(json.loads(json.dumps(saved)))
    assert replayed[0]["input_payload"] == first["input_payload"]
    assert replayed[1]["input_payload"] == second["input_payload"]
    assert first["request_id"] == "r1" and "event_schema_version" not in first


def test_missing_or_tampered_delta_base_is_rejected():
    encoder = WorkflowEventEncoder()
    first, second = [encoder.encode(input_event(request_id, "body " * 3000 + request_id))
                     for request_id in ("r1", "r2")]
    with pytest.raises(ValueError, match="base"):
        expand_workflow_events([second])
    broken = deepcopy(first)
    broken["input_payload"]["messages"][0]["content"] += "tampered"
    with pytest.raises(ValueError, match="digest"):
        expand_workflow_events([broken, second])


def test_public_workflow_persists_versioned_state_and_candidate_deltas(tmp_path):
    runner, model, runtime, _ = scenario(tmp_path, overturn=True)
    outcome = runner.run(runtime.strategy)
    raw = jsonable_encoder(outcome.events)
    states = [event for event in raw if event["kind"] == "workflow_state"]
    assert states and states[0]["review"]["version"] == "investigation-state-v1"
    encoder = WorkflowEventEncoder()
    saved = [encoder.encode(event) for event in raw]
    replayed = expand_workflow_events(json.loads(json.dumps(saved)))
    assert rebuild_workflow_state(saved) == runner.workflow_state.model_dump(mode="json")
    original_inputs = [event["input_payload"] for event in raw if event["kind"] == "model_input"]
    assert [event["input_payload"] for event in replayed if event["kind"] == "model_input"] == original_inputs
    original_hypotheses = [event["hypotheses"] for event in raw if event["kind"] == "hypothesis"]
    assert [event["hypotheses"] for event in replayed if event["kind"] == "hypothesis"] == original_hypotheses
    assert any(event.get("hypotheses_mode") == "append" for event in saved)
    assert any(event.get("workflow_state_delta") for event in saved)


def test_legacy_events_keep_original_meaning_and_state_is_not_recorded():
    old = [{"kind": "hypothesis", "hypotheses": [{"root_cause_entity": "app"}]},
           {"kind": "model_input", "input_digest": "old"}]
    assert expand_workflow_events(old) == old
    assert rebuild_workflow_state(old) == "not_recorded"


def test_saved_input_deltas_pass_the_public_rebuild_entry(tmp_path):
    from sre_agent.storage.runs import rebuild_model_input
    runner, _, runtime, ledger = scenario(tmp_path, overturn=True)
    outcome = runner.run(runtime.strategy)
    encoder = WorkflowEventEncoder()
    saved = [encoder.encode(event) for event in jsonable_encoder(outcome.events)]
    originals = [event for event in jsonable_encoder(outcome.events) if event["kind"] == "model_input"]
    assert any(event.get("input_payload_delta") for event in saved)
    for original in originals:
        messages, schemas, manifest = rebuild_model_input(saved,
            jsonable_encoder(ledger.all_evidence(runner.context)), original["request_id"])
        assert messages == original["input_payload"]["messages"]
        assert schemas == original["input_payload"]["schemas"]
        assert manifest.payload_digest == original["payload_digest"]


def test_evaluation_entry_stores_delta_events_that_contract_scoring_can_expand(tmp_path):
    from test_business_runtime import CandidateModel
    from test_runtime_profile import external_runtime
    from sre_agent.domain.models import BudgetConfig
    from sre_agent.evaluation.public_batch import _run_case
    from sre_agent.tools.snapshots import SnapshotReader
    external_runtime(tmp_path)
    row = _run_case({"alert_service": "edge", "alert": "errors", "prompt_version": "ops-lite-v2"},
        SnapshotReader(tmp_path), CandidateModel(), BudgetConfig(input_tokens=24_000), "c", "compact",
        {"strategy": "B2-coverage", "knowledge_mode": "off", "knowledge_version": None,
         "runtime_version": "business-investigation-v1", "guide_mode": "off"}, None)
    assert all(event.get("event_schema_version") == 4 for event in row["events"])
    assert any(event.get("input_payload_delta") for event in row["events"])
    assert rebuild_workflow_state(row["events"])["activity"] == "finalize"
    from sre_agent.evaluation.workflow_acceptance import RunArtifact, score_contracts
    artifact = RunArtifact(run_id="compact", source="scripted", fingerprint="test",
        allowed_services=("edge", "middle", "storage"),
        allowed_tools=("query_traces", "query_metrics"), budget=BudgetConfig(input_tokens=24_000),
        events=tuple(row["events"]), evidence=tuple(row["evidence"]),
        receipts=tuple(row["query_receipts"]), tool_attempts=row["tool_attempts"],
        model_attempts=row["actual_model_attempts"], input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"], stop_reason=row["stop_reason"],
        authorized_window={"start": "2023-11-14T22:13:20Z", "end": "2023-11-14T22:15:20Z"})
    persisted = RunArtifact.model_validate_json(artifact.model_dump_json())
    assert any(event.get("input_payload_delta") for event in persisted.events)
    assert score_contracts((persisted,)).protected_requests.value == 1.0
