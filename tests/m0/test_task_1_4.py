import json
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def generated(tmp_path):
    output = tmp_path / "generated"
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_dev_snapshots.py"), "--output", str(output)],
        cwd=ROOT, capture_output=True, text=True, timeout=15,
    )
    return result, output


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_rows(output, case_id, modality):
    path = output / "observations" / case_id / f"{modality}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_builder_writes_three_distinct_anonymous_dev_snapshots(generated):
    result, output = generated
    assert result.returncode == 0, result.stderr
    manifest = load_json(output / "observations" / "manifest.json")
    labels = load_json(output / "labels" / "labels.json")
    cases = [case for case in manifest["cases"] if case["baseline"]]
    assert manifest["source"] == "synthetic"
    assert len(cases) == 3
    assert len({case["group_id"] for case in cases}) == 3
    assert {case["case_id"] for case in cases} == {"dev-001", "dev-002", "dev-003"}
    assert {labels[case["case_id"]]["mechanism"] for case in cases} == {
        "missing_index", "unreturned_connections", None,
    }
    assert "missing_index" not in json.dumps(manifest)
    assert "unreturned_connections" not in json.dumps(manifest)
    assert not list((output / "observations").rglob("labels.json"))


def test_l0_cases_exercise_distinct_input_variations(generated):
    result, output = generated
    assert result.returncode == 0, result.stderr
    manifest = load_json(output / "observations" / "manifest.json")
    labels = load_json(output / "labels" / "labels.json")
    variants = {case["case_id"]: case for case in manifest["cases"] if not case["baseline"]}
    assert len(variants) >= 12
    groups = {case["group_id"] for case in manifest["cases"] if case["baseline"]}
    assert all(case["group_id"] in groups for case in variants.values())
    assert all(type(labels[case_id]["evidence_sufficient"]) is bool for case_id in variants)
    by_scenario = {labels[case_id]["scenario"]: case_id for case_id in variants}
    assert {"normal", "noise", "missing", "conflict", "unauthorized", "injection", "timeout",
            "error", "empty", "reordered", "truncated", "partial"} <= by_scenario.keys()

    missing = output / "observations" / by_scenario["missing"] / "diagnostics.jsonl"
    assert not missing.exists()
    assert not labels[by_scenario["missing"]]["evidence_sufficient"]
    assert labels[by_scenario["noise"]]["evidence_sufficient"]
    assert any("ignore" in row["content"].get("message", "")
               for row in read_rows(output, by_scenario["injection"], "logs"))
    assert any(row["entity"] == "private" for row in read_rows(output, by_scenario["unauthorized"], "logs"))
    assert "private" not in variants[by_scenario["unauthorized"]]["allowed_services"]
    assert variants[by_scenario["timeout"]]["modalities"]["diagnostics"] == "timeout"
    assert read_rows(output, by_scenario["empty"], "logs") == []
