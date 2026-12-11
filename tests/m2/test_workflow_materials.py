"""Source selection must not turn repeated or previously used incidents into holdouts."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.prepare_workflow_materials import (
    acquire_file, freeze_selection, scan_history, select_candidates, validate_source_tree,
)


def catalog():
    return [{"name": f"case-{system}-{i}", "system": system,
             "root_services": [f"service-{i}"], "chaos_types": ["PodFailure"],
             "n_required_faults": 1, "n_injected_faults": 1}
            for system in ("alpha", "beta") for i in range(10)]


def test_selection_excludes_same_configuration_even_with_a_new_case_name(tmp_path):
    rows = catalog()
    rows.append(rows[0] | {"name": "another-recording"})
    history = {"cases": {rows[0]["name"]: ["old/report.json"]}}
    result = select_candidates(rows, history, seed="frozen-before-observations")
    selected = result["candidates"]
    assert len(selected) == 14
    assert not any(r["system"] == "alpha" and r["root_services"] == ["service-0"]
                   for r in selected)
    assert len({r["group_id"] for r in selected}) == 14
    assert sum(r["split"] == "development" for r in selected) == 6
    assert sum(r["split"] == "acceptance_candidate" for r in selected) == 8
    assert {r["system"] for r in selected if r["split"] == "acceptance_candidate"} == {"alpha", "beta"}
    assert all(r["category"] is None and r["review_status"] == "pending" for r in selected)
    assert not result["ready_for_evaluation"]
    assert select_candidates(list(reversed(rows)), history, seed="frozen-before-observations") == result


def test_insufficient_sources_remain_incomplete_instead_of_reusing_groups():
    rows = catalog()[:3]
    result = select_candidates(rows, {"cases": {}}, seed="small")
    assert len(result["candidates"]) == 3
    assert result["shortfall"] == {"development": 3, "acceptance_candidate": 8}
    assert not result["ready_for_evaluation"]


def test_history_scans_content_and_paths_but_never_env_or_follows_symlinks(tmp_path):
    source = tmp_path / "history"
    source.mkdir()
    (source / "report.json").write_text('{"source":"case-alpha-0"}')
    (source / "case-beta-1").mkdir()
    (source / "case-beta-1" / "label.json").write_text("{}")
    (source / ".env.deepseek").write_text("case-alpha-2")
    result = scan_history(catalog(), {"old": source})
    assert set(result["cases"]) == {"case-alpha-0", "case-beta-1"}
    assert result["cases"]["case-beta-1"] == ["old/case-beta-1/label.json"]
    assert all(".env" not in r["path"] for r in result["files"])
    assert all(len(r["sha256"]) == 64 for r in result["files"])


def test_frozen_selection_cannot_be_overwritten(tmp_path):
    target = tmp_path / "selection.json"
    freeze_selection({"seed": "first"}, target)
    with pytest.raises(FileExistsError):
        freeze_selection({"seed": "second"}, target)
    assert json.loads(target.read_text()) == {"seed": "first"}


def test_history_matches_complete_case_names_and_handles_large_records(tmp_path):
    (tmp_path / "trace.jsonl").write_bytes(b" " * (1024 * 1024 - 5) +
        b'"case-alpha-1"\n"case-alpha-0-extra"')
    result = scan_history(catalog(), {"trace": tmp_path})
    assert set(result["cases"]) == {"case-alpha-1"}


def entry(data=b"source bytes"):
    return {"path": "cases/case-alpha-0/normal_logs.parquet", "size": len(data),
            "hash_type": "sha256", "hash": hashlib.sha256(data).hexdigest()}


def test_acquisition_verifies_bytes_and_resumes_without_another_download(tmp_path):
    def opener(url, timeout):
        return io.BytesIO(b"source bytes")

    assert acquire_file(tmp_path, entry(), opener=opener) == "downloaded"
    assert acquire_file(tmp_path, entry(), verify_only=True) == "verified"
    (tmp_path / entry()["path"]).write_bytes(b"broken bytes")
    with pytest.raises(ValueError, match="checksum"):
        acquire_file(tmp_path, entry(), verify_only=True)


@pytest.mark.parametrize("path", ["../outside.json", "cases/x/.env.deepseek", "cases/../../label.json"])
def test_acquisition_rejects_paths_outside_fixed_source_layout(tmp_path, path):
    with pytest.raises(ValueError, match="path"):
        acquire_file(tmp_path, entry() | {"path": path}, verify_only=True)


def test_corrupt_download_never_becomes_a_verified_source(tmp_path):
    with pytest.raises(ValueError, match="checksum"):
        acquire_file(tmp_path, entry(), opener=lambda *a, **k: io.BytesIO(b"wrong! bytes"))
    assert not (tmp_path / entry()["path"]).exists()


def source_tree():
    filenames = [f"{phase}_{family}.parquet" for phase in ("normal", "abnormal")
                 for family in ("traces", "logs", "metrics", "metrics_histogram", "metrics_sum")]
    filenames += [f"{name}.json" for name in ("env", "injection", "label", "causal_graph")]
    return [{"type": "file", "path": f"cases/example/{name}", "size": 12,
             "oid": "a" * 40} for name in filenames]


def test_source_tree_requires_all_modalities_and_keeps_answers_out_of_observations():
    records = validate_source_tree("example", source_tree())
    assert len(records) == 14
    assert sum(r["role"] == "telemetry" for r in records) == 10
    assert sum(r["role"] == "withheld_source_metadata" for r in records) == 4
    with pytest.raises(ValueError, match="incomplete"):
        validate_source_tree("example", source_tree()[:-1])
    changed = source_tree()
    changed[0] = changed[0] | {"path": "cases/another/normal_traces.parquet"}
    with pytest.raises(ValueError, match="incomplete"):
        validate_source_tree("example", changed)


def test_cli_rejects_duplicate_history_aliases_before_freezing(tmp_path):
    source = tmp_path / "catalog.jsonl"
    source.write_text("\n".join(json.dumps(row) for row in catalog()))
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "used.json").write_text('"case-alpha-0"')
    output = tmp_path / "selection.json"
    result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[2] /
        "scripts/prepare_workflow_materials.py"), "--catalog", str(source),
        "--history-root", f"old={first}", "--history-root", f"old={second}",
        "--output", str(output)], capture_output=True, text=True)
    assert result.returncode != 0
    assert not output.exists()
