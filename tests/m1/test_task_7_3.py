import json
from pathlib import Path
from subprocess import run
from sys import executable

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_frozen_split_groups_do_not_overlap():
    split = json.loads((ROOT / "evaluation/public/split.json").read_text(encoding="utf-8"))
    assert split["source_revision"] == "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"
    assert split["counts"] == {"catalog_cases": 90, "development_cases": 5,
                               "test_cases": 30, "test_groups": 25, "excluded_cases": 55}
    entries = split["development"] + split["test"] + split["excluded"]
    assert len({row["upstream_case"] for row in entries}) == 90
    assert {row["group"] for row in split["development"]}.isdisjoint(row["group"] for row in split["test"])
    assert len({row["service"] for row in split["test"]}) == 5
    assert len({row["fault"] for row in split["test"]}) == 5
    assert len({row["case_id"] for row in split["test"]}) == 30


def test_frozen_split_is_reproducible_from_verified_catalog(tmp_path):
    if not (ROOT / "artifacts/m1/rcaeval-raw/catalog.json").is_file():
        pytest.skip("pinned catalog cache is not available")
    output = tmp_path / "split.json"
    command = [executable, "scripts/split_cases.py", "--output", str(output)]
    result = run(command, cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert output.read_bytes() == (ROOT / "evaluation/public/split.json").read_bytes()
    assert run(command, cwd=ROOT, capture_output=True, timeout=15).returncode != 0
