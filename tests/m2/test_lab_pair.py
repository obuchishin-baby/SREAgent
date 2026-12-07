import importlib.util
import json

import pytest

from sre_agent.domain.models import BudgetConfig, Candidate
from sre_agent.domain.ports import GenerationResponse, TokenUsage
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.evaluation.lab_diagnostics import diagnose_case
from sre_agent.tools.snapshots import SnapshotReader


def local_reader(root):
    (root / "local-lab-101").mkdir()
    (root / "manifest.json").write_text(json.dumps({"source": "local-postgresql-fault-lab", "cases": [{
        "case_id": "local-lab-101", "allowed_services": ["checkout", "database"],
        "window": {"start": 1700000000, "end": 1700000120},
        "modalities": {"metrics": "available", "logs": "available", "diagnostics": "available"}}]}))
    for name in ("metrics", "logs", "diagnostics"):
        (root / "local-lab-101" / f"{name}.jsonl").write_text("")
    return SnapshotReader(root)


def refusal():
    return GenerationResponse(output=Candidate(root_cause_entity="database", granularity="entity",
        status="insufficient_evidence"), usage=TokenUsage(input_tokens=50, output_tokens=20))


def test_local_entry_uses_explicit_frozen_budget(tmp_path):
    result = diagnose_case(local_reader(tmp_path), "local-lab-101", "B2", ScriptedModel([refusal()]),
                           budget=BudgetConfig(input_tokens=24000, generation_requests=1))
    assert result["status"] == "completed" and result["actual_model_attempts"] == 1


def test_pair_batch_resume_does_not_repeat_model_requests(tmp_path):
    assert importlib.util.find_spec("sre_agent.evaluation.lab_pair"), "paired evaluation entry is missing"
    from sre_agent.evaluation.lab_pair import run_batch
    reader = local_reader(tmp_path)
    directory = tmp_path / "results"
    directory.mkdir()
    budget = BudgetConfig(input_tokens=24000, generation_requests=1)
    manifest = {"cases": ["local-lab-101"], "methods": ["B2"], "slots": ["local-lab-101:B2:1"],
                "max_runs": 1, "max_total_cost_usd": "0.1", "budget": budget.model_dump(),
                "price": {"input_per_million": ".30", "output_per_million": "1.20"}}
    model = ScriptedModel([refusal()])
    first = run_batch(manifest, reader, directory, model)
    assert first["finished"] == 1 and first["failed"] == 0
    assert model.remaining == 0
    assert run_batch(manifest, reader, directory, model) == first


@pytest.mark.parametrize("variant", ["valid", "alternate", "unknown_ref", "wrong_mechanism", "removed",
                                     "entity_only", "removed_confirmed", "altered_record", "failed"])
def test_pair_scoring_checks_independent_support_sets(variant):
    assert importlib.util.find_spec("sre_agent.evaluation.lab_pair"), "paired scoring is missing"
    from sre_agent.evaluation.lab_pair import score_saved_run
    from sre_agent.domain.models import SourceRecord
    raw = [SourceRecord(source_record_id=f"r{n}", entity="database", event_time=1700000010,
                        original_location="capture.json", content={"observed": n}).model_dump(mode="json")
           for n in range(8)]
    selected = list(range(4, 8)) if variant == "alternate" else list(range(4))
    refs = [f"ev-{n}" for n in selected]
    answer = {"entity": "database", "mechanism": "unreturned_connections", "sufficient": variant not in {"removed", "removed_confirmed"},
              "support_sets": [[f"r{n}" for n in range(4)], [f"r{n}" for n in range(4, 8)]]}
    finding = {"root_cause_entity": "database", "mechanism": "missing_index" if variant == "wrong_mechanism"
               else "unreturned_connections", "status": "insufficient_evidence" if variant == "removed"
               else "supported", "supporting_evidence_ids": ["fake"] if variant == "unknown_ref" else refs}
    if variant == "entity_only":
        finding["mechanism"] = None
    if variant == "failed":
        finding["status"] = "insufficient_evidence"
    returned = [dict(raw[n]) for n in selected]
    if variant == "altered_record":
        returned[0] = dict(returned[0], content={"observed": 999})
    row = {"status": "failed" if variant == "failed" else "completed", "raw_candidate": finding,
           "report": {"status": finding["status"], "findings": [finding]},
           "events": [{"result": {"status": "ok", "evidence_ids": refs, "records": returned}}]}
    score = score_saved_run(answer, row, raw)
    assert score["supported_mechanism"] == (variant in {"valid", "alternate"})
    assert score["correct_abstention"] == (variant == "removed")
    assert score["wrong_confirmation"] == (variant in {"unknown_ref", "wrong_mechanism", "removed_confirmed", "altered_record"})


@pytest.mark.parametrize("allow_tools", [False, True])
def test_model_schema_constrains_entities_to_the_authorized_service_ids(allow_tools):
    from sre_agent.agent.context import encode, estimate_tokens
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, protocol_instruction

    messages = [{"role": "system", "content": "Investigate"},
                {"role": "user", "content": json.dumps({"allowed_services": ["checkout", "database"]})}]
    schemas = [{"type": "function", "function": {"name": "query_metrics", "parameters": {"type": "object"}}}] if allow_tools else []
    def transport(request, timeout):
        body = json.loads(request.data)
        parameters = body["tools"][0]["function"]["parameters"]
        candidate = parameters["properties"]["decision"]["anyOf"][-1]["properties"]["arguments"] if allow_tools else parameters
        assert candidate["properties"]["root_cause_entity"].get("enum") == ["checkout", "database"]
        assert estimate_tokens(messages, schemas) == 64 + len(encode([
            [protocol_instruction(allow_tools), *messages], body["tools"]]).encode())
        value = {"root_cause_entity": "database", "status": "insufficient_evidence"}
        arguments = {"decision": {"name": "submit_candidate", "arguments": value}} if allow_tools else value
        return {"choices": [{"message": {"tool_calls": [{"type": "function", "function": {
            "name": "investigation_step" if allow_tools else "submit_candidate", "arguments": json.dumps(arguments)}}]}}]}
    result = DeepSeekModel(DeepSeekConfig("test", "fake"), transport=transport).generate(messages, schemas, 500)
    assert result.output.root_cause_entity == "database"


def test_model_rejects_a_pool_qualified_service_alias_before_publication():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, ModelProtocolError
    messages = [{"role": "user", "content": json.dumps({"allowed_services": ["database"]})}]
    response = {"usage": {"prompt_tokens": 100, "completion_tokens": 20}, "choices": [{"message": {
        "tool_calls": [{"type": "function", "function": {"name": "submit_candidate", "arguments": json.dumps({
            "root_cause_entity": "database/lab-pool", "status": "supported"})}}]}}]}
    model = DeepSeekModel(DeepSeekConfig("test", "fake"), transport=lambda *_: response)
    with pytest.raises(ModelProtocolError) as error:
        model.generate(messages, [], 500)
    assert error.value.issue == "invalid_candidate_entity"
    assert error.value.usage.input_tokens == 100


@pytest.mark.parametrize("prepared,nested", [(False, False), (True, False), (False, True), (True, True)])
def test_metric_pool_filter_accepts_legacy_labels_and_partial_dimensions(tmp_path, prepared, nested):
    from sre_agent.domain.models import RunContext, RunInput
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry
    from sre_agent.tools.metric_ranking import rank_metrics
    reader = local_reader(tmp_path)
    content = {"signal": "pool_in_use", "value": 2, "capacity": 2}
    content.update({"dimensions": {"pool_id": "p", "instance": "a"}} if nested else {"pool_id": "p"})
    record = {"source_record_id": "pool", "entity": "database", "event_time": 1700000100,
              "original_location": "capture.json", "content": content}
    (tmp_path / "local-lab-101/metrics.jsonl").write_text(json.dumps(record) + "\n")
    context = RunContext(run_id="pool-filter", dataset_snapshot_id="local-lab-101", software_version="test",
        allowed_services={"checkout", "database"}, request=RunInput(alert="timeouts", alert_service="checkout",
        window_start=1700000000, window_end=1700000120))
    if prepared:
        rank_metrics(reader, context, prepare=True)
    tools = ToolRegistry(context, reader, ledger=EvidenceLedger())
    result = tools.dispatch("query_metrics", {"service": "database", "dimensions": {"pool_id": "p"},
        "window_start": 1700000000, "window_end": 1700000120})
    assert result.status == "ok" and result.records[0].content == content
    assert tools.dispatch("query_metrics", {"service": "database", "dimensions": {"pool_id": "other"},
        "window_start": 1700000000, "window_end": 1700000120}).status == "empty"


def test_model_indicator_contract_excludes_log_events():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, ModelProtocolError
    state = {"allowed_services": ["database"], "observations": [
        {"source": "snapshot:c:metrics", "records": [{"content": {"signal": "pool_in_use"}}]},
        {"source": "snapshot:c:logs", "records": [{"content": {"event": "pool_timeout"}}]}]}
    messages = [{"role": "user", "content": json.dumps(state)}]
    seen = []
    def transport(request, timeout):
        body = json.loads(request.data)
        indicator = body["tools"][0]["function"]["parameters"]["properties"]["indicator"]
        assert indicator["anyOf"][0].get("enum") == ["pool_in_use"]
        seen.append(indicator)
        return {"usage": {"prompt_tokens": 100, "completion_tokens": 20}, "choices": [{"message": {
            "tool_calls": [{"type": "function", "function": {"name": "submit_candidate", "arguments": json.dumps({
                "root_cause_entity": "database", "indicator": "pool_timeout", "status": "supported"})}}]}}]}
    with pytest.raises(ModelProtocolError) as error:
        DeepSeekModel(DeepSeekConfig("test", "fake"), transport=transport).generate(messages, [], 500)
    assert error.value.issue == "invalid_candidate_indicator"
