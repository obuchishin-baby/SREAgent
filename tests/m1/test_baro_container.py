import json
import runpy
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_baro_container_is_offline_unprivileged_and_has_no_answers_or_credentials():
    services = json.loads((ROOT / "compose.evaluation.yaml").read_bytes())["services"]
    baro = services["baro"]
    assert baro["network_mode"] == "none" and baro["read_only"] and "ALL" in baro["cap_drop"]
    assert "no-new-privileges:true" in baro["security_opt"] and not baro.get("environment")
    assert baro["profiles"] == ["baro"] and baro["image"] != services["runner"]["image"]
    assert {mount["target"]: bool(mount.get("read_only")) for mount in baro["volumes"]} == {
        "/eval/observations": True, "/eval/results": False,
    }
    assert baro["volumes"] == services["runner"]["volumes"]
    dockerfile = (ROOT / "scripts/Dockerfile.baro").read_text()
    assert [line for line in dockerfile.splitlines() if line.startswith("USER ")][-1] == "USER 10001:10001"


def test_baro_resumes_only_matching_terminal_rows_without_retrying_failures(tmp_path):
    run_cases = runpy.run_path(str(ROOT / "scripts/run_baro.py"))["run_cases"]
    cases = [{"case_id": "first"}, {"case_id": "second"}]
    output = tmp_path / "BARO.jsonl"
    digest = "a" * 64

    def interrupted(root, case):
        if case == cases[0]:
            raise ValueError("case input unavailable")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_cases(tmp_path, cases, output, interrupted, digest)
    prefix = output.read_bytes()
    assert json.loads(prefix)["status"] == "failed"
    calls = []

    def rank(root, case):
        calls.append(case["case_id"])
        return ["service_cpu"]

    run_cases(tmp_path, cases, output, rank, digest)
    complete = output.read_bytes()
    assert complete.startswith(prefix) and len(complete.splitlines()) == 2
    run_cases(tmp_path, cases, output, rank, digest)
    with pytest.raises(ValueError, match="frozen batch"):
        run_cases(tmp_path, cases, output, rank, "b" * 64)
    assert output.read_bytes() == complete and calls == ["second"]
