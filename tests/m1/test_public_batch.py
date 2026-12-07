import json
from importlib.util import find_spec
from pathlib import Path

import pytest

from sre_agent.agent.model import PROMPT_VERSION
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.domain.models import BudgetConfig, Candidate, TimeWindow
from sre_agent.domain.ports import GenerationResponse, TokenUsage
from sre_agent.evaluation.blind import audit_observations
from sre_agent.tools.public_data import export_case
from sre_agent.tools.snapshots import SnapshotReader


def test_public_batch_runs_both_methods_once_and_resumes_without_model_calls(tmp_path):
    assert find_spec("sre_agent.evaluation.public_batch"), "public batch entry point is missing"
    from sre_agent.evaluation.public_batch import run_batch

    start = 1705348800
    root = tmp_path / "observations"
    export_case(tmp_path, root, "public-test-001", TimeWindow(start=start, end=start + 120), ["frontend"])
    boundary = {"observations": audit_observations(root), "knowledge": {}}
    manifest = {
        "cases": ["public-test-001"], "slots": ["public-test-001:B1", "public-test-001:B2"],
        "observation_files": boundary["observations"], "reviewed_knowledge_files": {},
        "max_runs": 2, "max_total_cost_usd": "1.00", "provider": "deepseek", "model": "deepseek-flash",
        "prompt_version": PROMPT_VERSION, "knowledge_mode": "off", "alert_service": "frontend", "alert": "alert",
        "budget": BudgetConfig(generation_requests=1).model_dump(mode="json"),
        "cost_basis": {"input_per_million": "0.30", "output_per_million": "1.20", "currency": "USD"},
    }
    target = tmp_path / "results"
    target.mkdir()
    refusal = GenerationResponse(
        output=Candidate(root_cause_entity="frontend", granularity="entity", status="insufficient_evidence"),
        usage=TokenUsage(input_tokens=100, output_tokens=50),
    )
    model = ScriptedModel([refusal, refusal])
    reader = SnapshotReader(root)
    with pytest.raises(ValueError, match="frozen inputs"):
        run_batch(manifest, reader, target, model, boundary=boundary | {"knowledge": {"changed": "hash"}})
    assert not list(target.iterdir())
    assert run_batch(manifest, reader, target, model, boundary=boundary)["finished"] == 2
    assert run_batch(manifest, reader, target, model, boundary=boundary)["finished"] == 2
    for method in ("B1", "B2"):
        result = json.loads((target / f"{method}.jsonl").read_text(encoding="utf-8"))
        assert result["method"] == method and result["actual_model_attempts"] == 1
        assert result["status"] == "completed" and result["cost_usd"] is None
        assert result["estimated_cost_upper_usd"] == 0.00009
    assert model.remaining == 0


def test_public_ablation_persists_each_repeat_and_uses_the_requested_knowledge_method(tmp_path, monkeypatch):
    from sre_agent.evaluation.public_batch import run_batch
    from sre_agent.evaluation.blind import audit_knowledge

    monkeypatch.delenv("SRE_VECTOR_DATABASE_URL", raising=False)
    knowledge = Path(__file__).resolve().parents[2] / "knowledge"
    root = tmp_path / "observations"
    export_case(tmp_path, root, "public-test-001", TimeWindow(start=1705348800, end=1705348920), ["frontend"])
    boundary = {"observations": audit_observations(root), "knowledge": audit_knowledge(knowledge)}
    case_id = "public-test-001"
    profiles = {
        "B1": {"strategy": "B1", "knowledge_mode": "off", "knowledge_version": None},
        "B2": {"strategy": "B2", "knowledge_mode": "off", "knowledge_version": None},
        "B3-keyword": {"strategy": "B2", "knowledge_mode": "keyword", "knowledge_version": "m2-v1"},
        "B3-hybrid": {"strategy": "B2", "knowledge_mode": "hybrid", "knowledge_version": "m2-v1"},
    }
    slots = [f"{case_id}:{method}:{repeat}" for method in profiles for repeat in range(1, 4)]
    manifest = {
        "cases": [case_id], "methods": profiles, "repeats": 3, "slots": slots,
        "observation_files": boundary["observations"], "reviewed_knowledge_files": boundary["knowledge"],
        "max_runs": len(slots), "max_total_cost_usd": "1.00", "provider": "deepseek", "model": "deepseek-flash",
        "prompt_version": PROMPT_VERSION, "alert_service": "frontend", "alert": "request histogram buckets",
        "budget": BudgetConfig(generation_requests=1).model_dump(mode="json"),
        "cost_basis": {"input_per_million": "0.30", "output_per_million": "1.20", "currency": "USD"},
    }
    target = tmp_path / "results"
    target.mkdir()
    refusal = GenerationResponse(output=Candidate(root_cause_entity="frontend", granularity="entity",
                                                 status="insufficient_evidence"), usage=TokenUsage(input_tokens=5, output_tokens=2))
    model = ScriptedModel([refusal] * len(slots))
    result = run_batch(manifest, SnapshotReader(root), target, model, boundary=boundary, knowledge_root=knowledge)
    assert result["finished"] == 12 and result["failed"] == 0
    for method, profile in profiles.items():
        rows = [json.loads(row) for row in (target / f"{method}.jsonl").read_text(encoding="utf-8").splitlines()]
        assert [row["repeat"] for row in rows] == [1, 2, 3]
        modes = {event["result"]["mode"] for row in rows for event in row["events"]
                 if event.get("result") and event["result"]["source"] == "search_runbooks"}
        assert modes == ({"keyword_fallback"} if method == "B3-hybrid" else
                         {"keyword"} if profile["knowledge_mode"] == "keyword" else set())
