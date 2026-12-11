"""Capability-removal controls keep incident identity and never expose hidden files."""

import hashlib
import json

import pytest

from scripts.build_workflow_review_views import build_views


def source(tmp_path):
    root = tmp_path / "source"
    case = root / "external-307"
    case.mkdir(parents=True)
    for modality in ("metrics", "logs", "traces"):
        (case / f"{modality}.jsonl").write_bytes((modality + "\n").encode())
    (root / "manifest.json").write_text(json.dumps({"source": "ops-lite-telemetry-v1",
        "cases": [{"case_id": "external-307", "allowed_services": ["front", "checkout"],
                   "window": {"start": 1, "end": 2},
                   "modalities": {m: "available" for m in ("metrics", "logs", "traces")}}]}))
    hashes = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in root.rglob("*") if p.is_file()}
    plan = {"views": [{"group_id": "original-incident", "source_case_id": "external-307",
                       "case_id": "external-407", "remove_modalities": ["logs", "traces"]}],
            "source_files": hashes}
    return root, plan


def test_view_retains_metrics_scope_and_group_while_hiding_missing_capabilities(tmp_path):
    root, plan = source(tmp_path)
    out = tmp_path / "bundle"
    audit = build_views(root, out, plan)
    assert (out / "observations/external-407/metrics.jsonl").read_bytes() == b"metrics\n"
    assert (out / "observations/external-407/logs.jsonl").read_bytes() == b""
    assert (out / "observations/external-407/traces.jsonl").read_bytes() == b""
    visible = json.loads((out / "observations/manifest.json").read_text())
    assert visible["cases"][0]["allowed_services"] == ["front", "checkout"]
    assert visible["cases"][0]["window"] == {"start": 1, "end": 2}
    assert visible["cases"][0]["modalities"] == {
        "metrics": "available", "logs": "unavailable", "traces": "unavailable"}
    assert audit["groups"] == 1
    assert audit["views"][0]["group_id"] == "original-incident"
    assert not audit["ready_for_evaluation"]
    assert not (out / "observations/answers").exists()
    assert (root / "external-307/logs.jsonl").read_bytes() == b"logs\n"
    assert audit["views"][0]["removed_records"] == {"logs": 1, "traces": 1}


def test_changed_source_is_rejected_before_publishing_any_view(tmp_path):
    root, plan = source(tmp_path)
    (root / "external-307/metrics.jsonl").write_bytes(b"changed\n")
    with pytest.raises(ValueError, match="source hash"):
        build_views(root, tmp_path / "out", plan)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("field,value", [("case_id", "../escape"), ("source_case_id", "../escape"),
                                        ("remove_modalities", ["metrics", "unknown"])])
def test_invalid_plan_rejected_before_output(tmp_path, field, value):
    root, plan = source(tmp_path)
    plan["views"][0][field] = value
    with pytest.raises(ValueError):
        build_views(root, tmp_path / "out", plan)
    assert not (tmp_path / "out").exists()


def test_duplicate_incident_variants_cannot_increase_group_count(tmp_path):
    root, plan = source(tmp_path)
    plan["views"].append(plan["views"][0] | {"case_id": "external-507"})
    with pytest.raises(ValueError, match="one view per incident"):
        build_views(root, tmp_path / "out", plan)
