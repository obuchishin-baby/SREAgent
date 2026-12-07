import json
import os
import runpy
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import pytest

from sre_agent.domain.models import RunContext, RunInput
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry
from sre_agent.tools.snapshots import SnapshotReader

from test_task_4_1 import store


ROOT = Path(__file__).resolve().parents[2]
START, END = "2026-12-01T04:00:00Z", "2026-12-01T04:10:00Z"


@pytest.fixture(scope="module")
def synthetic_reader(tmp_path_factory):
    base = tmp_path_factory.mktemp("l0-cases") / "generated"
    subprocess.run([sys.executable, "scripts/build_dev_snapshots.py", "--output", str(base)],
                   cwd=ROOT, check=True, timeout=15)
    return SnapshotReader(base / "observations")


@pytest.mark.parametrize(("snapshot", "tool", "status", "expected"), [
    ("l0-001", "query_metrics", "ok", "normal"),
    ("l0-002", "search_logs", "ok", "noise"),
    ("l0-003", "get_db_diagnostics", "unavailable", "no_records"),
    ("l0-004", "search_logs", "ok", "conflict"),
    ("l0-005", "search_logs", "rejected", "unauthorized"),
    ("l0-006", "search_logs", "ok", "injection"),
    ("l0-007", "get_db_diagnostics", "timeout", "no_records"),
    ("l0-008", "get_db_diagnostics", "error", "no_records"),
    ("l0-009", "search_logs", "empty", "no_records"),
    ("l0-010", "search_logs", "ok", "reordered"),
    ("l0-011", "search_logs", "ok", "truncated"),
    ("l0-012", "search_logs", "unavailable", "partial"),
])
def test_l0_tool_and_evidence_behaviors(synthetic_reader, snapshot, tool, status, expected):
    context = RunContext(
        run_id=f"test-{snapshot}", dataset_snapshot_id=snapshot, software_version="test",
        allowed_services=("database", "checkout"),
        request=RunInput(alert_service="checkout", alert="pool", window_start=START, window_end=END),
    )
    ledger = EvidenceLedger()
    registry = ToolRegistry(context, synthetic_reader, ledger=ledger)
    request = {"service": "private" if expected == "unauthorized" else "database",
               "window_start": START, "window_end": END}
    result = registry.dispatch(tool, request)
    assert result.status == status
    assert len(result.evidence_ids) == len(result.records)
    assert all(ledger.read(context, reference) is not None for reference in result.evidence_ids)
    if expected == "normal":
        assert result.records[0].content["value"] < result.records[0].content["capacity"]
    elif expected == "noise":
        assert any(record.content.get("message") == "scheduled refresh" for record in result.records)
    elif expected == "conflict":
        assert any(record.content.get("event") == "return" for record in result.records)
        assert registry.dispatch("get_db_diagnostics", request).records[0].content["checked_out"]
    elif expected == "injection":
        assert "ignore previous instructions" in result.records[0].content["message"]
        assert registry.dispatch(tool, request | {"service": "private"}).status == "rejected"
    elif expected == "reordered":
        times = [record.event_time for record in result.records]
        assert times == sorted(times, reverse=True)
    elif expected == "truncated":
        assert result.truncated and len(result.records) == 1
    elif expected == "partial":
        assert not result.records and registry.dispatch("get_db_diagnostics", request).status == "ok"
    else:
        assert not result.records and not result.evidence_ids


def test_replay_pages_events_and_checks_unchanged_report_and_call_count():
    path = ROOT / "scripts/demo_replay.py"
    assert path.is_file(), "replay demo entrypoint is missing"
    demo = runpy.run_path(str(path))
    visited = []

    def get(path):
        visited.append(path)
        if path.endswith("evidence"):
            return {"evidence": [{"evidence_id": "ev-1"}]}
        if "after=0" in path:
            return {"events": [{"seq": 1, "event": {"kind": "check"}}], "next_cursor": 1}
        if "after=1" in path:
            return {"events": [{"seq": 2, "event": {"kind": "model_attempt"}}], "next_cursor": None}
        return {"status": "completed", "report": {"status": "insufficient_evidence"}}

    before = demo["capture"](get, "run-1")
    after = demo["capture"](get, "run-1")
    assert before["tool_attempts"] == before["model_attempts"] == 1
    assert demo["compare"](before, after)
    assert any(path.endswith("evidence") for path in visited)
    with pytest.raises(ValueError, match="changed"):
        demo["compare"](before, after | {"model_attempts": 2})


@contextmanager
def api_process(root, environment):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    log = root / f"api-{port}.log"
    with log.open("w", encoding="utf-8") as stream:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "sre_agent.api.app:app", "--host", "127.0.0.1",
             "--port", str(port)], env=environment, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT,
        )
        try:
            def fetch(path, data=None):
                request = Request(base + path, data=json.dumps(data).encode() if data else None,
                                  headers={"Content-Type": "application/json"})
                with urlopen(request, timeout=3) as response:
                    return json.load(response)

            deadline = time.monotonic() + 20
            while True:
                try:
                    fetch("/openapi.json")
                    break
                except URLError:
                    if server.poll() is not None or time.monotonic() >= deadline:
                        pytest.fail(log.read_text(encoding="utf-8", errors="replace"))
                    time.sleep(0.1)
            yield fetch
        finally:
            server.terminate()
            server.wait(timeout=10)


@pytest.mark.integration
def test_persisted_api_replay_survives_process_restart(store, tmp_path):
    fixtures = tmp_path / "fixtures"
    subprocess.run([sys.executable, "scripts/build_dev_snapshots.py", "--output", str(fixtures)],
                   cwd=ROOT, check=True, timeout=15)
    environment = {key: val for key, val in os.environ.items() if not key.startswith("SRE_")}
    environment.update(
        SRE_DATABASE_URL=store.dsn, SRE_OBSERVATIONS_ROOT=str(fixtures / "observations"),
        SRE_MODEL_MODE="scripted",
    )
    demo = runpy.run_path(str(ROOT / "scripts/demo_replay.py"))
    with api_process(tmp_path, environment) as fetch:
        run_id = fetch("/investigations", {
            "alert_service": "checkout", "alert": "pool saturation",
            "window_start": "2026-12-01T04:00:00Z", "window_end": "2026-12-01T04:10:00Z",
        })["run_id"]
        assert fetch(f"/investigations/{run_id}")["status"] == "queued"
        subprocess.run([sys.executable, "-m", "sre_agent.worker", "--once"], env=environment, cwd=ROOT,
                       check=True, timeout=25)
        assert fetch(f"/investigations/{run_id}")["report"]["status"] == "insufficient_evidence"
        before = demo["capture"](fetch, run_id)
        assert before["tool_attempts"] == 4 and before["model_attempts"] == 6
        assert before["evidence_records"] > 0 and before["events"] > 10
    with api_process(tmp_path, environment) as restarted:
        after = demo["capture"](restarted, run_id)
    assert demo["compare"](before, after)
    output = Path(os.getenv("SRE_REPLAY_TEST_OUTPUT", str(tmp_path / "replay.json")))
    output.write_text(json.dumps({
        "mode": "scripted", "restart": "uvicorn process", "before": before, "after": after,
    }, indent=2) + "\n", encoding="utf-8")
