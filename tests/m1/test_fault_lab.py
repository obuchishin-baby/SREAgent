import json
import os
from pathlib import Path
from subprocess import run
from sys import executable

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.integration
def test_fault_lab_records_real_leaks_and_index_restoration(tmp_path):
    script = ROOT / "experiments" / "run_lab.py"
    assert script.is_file(), "isolated PostgreSQL experiment entry point is missing"
    dsn = os.getenv("SRE_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("isolated PostgreSQL is required")
    output = tmp_path / "experiment.json"
    result = run([executable, str(script), "--output", str(output), "--rows", "30000"],
                 cwd=ROOT, capture_output=True, text=True, timeout=90,
                 env=os.environ | {"SRE_LAB_ADMIN_URL": dsn})
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["database"].startswith("sre_fault_lab_")
    normal, leaking, repaired = report["lifecycle"]
    assert normal["pool_after"]["checked_out"] == repaired["pool_after"]["checked_out"] == 0
    assert leaking["pool_after"]["checked_out"] == leaking["pool_after"]["capacity"] == 2
    assert any(event["event"] == "pool_timeout" for event in leaking["events"])
    assert all(event["backend_pid"] > 0 for event in normal["events"] if event["event"] == "checkout")
    assert all(event["query_ms"] > 0 for event in normal["events"] if event["event"] == "query_finished")
    assert [phase["index_present"] for phase in report["index"]] == [True, False, True]
    plans = [json.dumps(phase["plan"]) for phase in report["index"]]
    assert "Index" in plans[0] and "Seq Scan" in plans[1] and "Index" in plans[2]
    assert all(phase["pool_after"]["checked_out"] == 0 for phase in report["index"])
