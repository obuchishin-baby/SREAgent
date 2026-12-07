import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sre_agent.domain.models import TimeWindow
from sre_agent.tools.public_data import export_case


ROOT = Path(__file__).resolve().parents[2]


def test_test_export_removes_fault_keys_but_preserves_service_relations(tmp_path):
    raw = tmp_path / "re2ob_checkoutservice_delay_1"
    raw.mkdir()
    (raw / "logs.parquet").touch()
    time = 1705348800
    export_case(
        raw, tmp_path / "observations", "public-test-001",
        TimeWindow(start=time, end=time + 60), ["checkoutservice", "currencyservice"],
        rows=lambda path: iter([{"timestamp": time, "container_name": "checkoutservice",
                                 "message": f"currencyservice timeout root_cause=checkoutservice {raw.name}"}]),
    )
    observations = tmp_path / "observations"
    record = json.loads((observations / "public-test-001/logs.jsonl").read_text(encoding="utf-8"))
    content = record["content"]["message"]
    assert "currencyservice timeout" in content and raw.name not in content and "root_cause" not in content
    assert json.loads((observations / "manifest.json").read_text(encoding="utf-8"))["split"] == "test"


def test_boundary_audit_rejects_extra_files_and_knowledge_labels(tmp_path):
    from sre_agent.evaluation.blind import audit_observations, audit_knowledge

    root = tmp_path / "observations"
    export_case(tmp_path, root, "public-test-001", TimeWindow(start=1705348800, end=1705348860), ["checkoutservice"])
    assert audit_observations(root, ["public-test-001"])
    (root / "answers.jsonl").touch()
    with pytest.raises(ValueError, match="unexpected observation path"):
        audit_observations(root, ["public-test-001"])

    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    (knowledge / "runbook.md").write_text("Investigate checkoutservice and currencyservice.", encoding="utf-8")
    assert audit_knowledge(knowledge)
    (knowledge / "runbook.md").write_text("Diagnosis for public-test-001", encoding="utf-8")
    with pytest.raises(ValueError, match="answer marker"):
        audit_knowledge(knowledge)


def test_container_mounts_run_and_score_inputs_separately():
    config = json.loads((ROOT / "compose.evaluation.yaml").read_text(encoding="utf-8"))["services"]
    runner = config["runner"]
    scorer = config["scorer"]
    assert {mount["target"] for mount in runner["volumes"]} == {"/eval/observations", "/eval/results"}
    assert next(mount for mount in runner["volumes"] if mount["target"] == "/eval/observations")["read_only"]
    assert {mount["target"] for mount in scorer["volumes"]} == {"/eval/answers", "/eval/results"}
    assert scorer["network_mode"] == "none" and all(mount["read_only"] for mount in scorer["volumes"])


def test_frozen_probe_rejects_writable_manifest_and_hash_drift(tmp_path, monkeypatch):
    from sre_agent.evaluation import isolation

    manifest = tmp_path / "frozen.json"
    manifest.write_text(json.dumps({"observation_files": {"a": "digest"}, "reviewed_knowledge_files": {}}))
    boundary = {"observations": {"a": "digest"}, "knowledge": {}}
    mount = SimpleNamespace(f_flag=0)
    monkeypatch.setattr(isolation.os, "statvfs", lambda path: mount, raising=False)
    monkeypatch.setattr(isolation.os, "ST_RDONLY", 1, raising=False)
    with pytest.raises(ValueError, match="read-only"):
        isolation.verify_frozen_inputs(boundary, manifest)
    mount.f_flag = 1
    isolation.verify_frozen_inputs(boundary, manifest)
    with pytest.raises(ValueError, match="digest differs"):
        isolation.verify_frozen_inputs(boundary, manifest, "wrong-build")
    with pytest.raises(ValueError, match="frozen inputs"):
        isolation.verify_frozen_inputs(boundary | {"knowledge": {"extra": "digest"}}, manifest)
