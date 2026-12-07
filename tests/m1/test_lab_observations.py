import json
from importlib.util import find_spec
from pathlib import Path

from sre_agent.tools.snapshots import SnapshotReader


def test_lab_snapshot_uses_only_measured_states_and_anonymous_case_names(tmp_path):
    assert find_spec("sre_agent.evaluation.lab_observations"), "real lab observation adapter is missing"
    from sre_agent.evaluation.lab_observations import export_lab

    raw = tmp_path / "source.json"
    start, end = "2026-12-01T00:00:00Z", "2026-12-01T00:00:02Z"
    raw.write_text(json.dumps({"database": "sre_fault_lab_test", "index": [], "lifecycle": [
        {"phase": "secret-injection", "start": start, "end": end,
         "pool_after": {"capacity": 2, "checked_out": 2},
         "events": [{"event": "lease_observed", "time": "2026-12-01T00:00:01Z", "request_id": "secret-injection-1",
                     "backend_pid": 42, "connection_id": 1, "lifecycle_events_complete": True}]}
    ]}), encoding="utf-8")
    root = tmp_path / "observations"
    mapping = export_lab(raw, root)
    assert mapping == {"local-lab-001": "secret-injection"}
    assert "local-lab-001" in SnapshotReader(root).cases
    exported = "".join(path.read_text(encoding="utf-8") for path in root.rglob("*.json*"))
    assert "secret-injection" not in exported
    assert '"checked_out": true' in exported
    assert "source.json#event=" in exported


def test_lab_diagnostics_runs_all_methods_on_the_same_captured_case(tmp_path):
    assert find_spec("sre_agent.evaluation.lab_diagnostics"), "lab diagnosis entry point is missing"
    from sre_agent.agent.scripted import ScriptedModel
    from sre_agent.domain.models import Candidate
    from sre_agent.domain.ports import GenerationResponse
    from sre_agent.evaluation.lab_diagnostics import diagnose_case
    from sre_agent.evaluation.lab_observations import export_lab

    raw = tmp_path / "source.json"
    raw.write_text(json.dumps({"database": "sre_fault_lab_test", "index": [], "lifecycle": [
        {"phase": "local", "start": "2026-12-01T00:00:00Z", "end": "2026-12-01T00:00:02Z",
         "events": [], "pool_after": {"capacity": 2, "checked_out": 0}}
    ]}), encoding="utf-8")
    directory = tmp_path / "observations"
    export_lab(raw, directory)
    refusal = GenerationResponse(output=Candidate(root_cause_entity="database", granularity="entity",
                                                 status="insufficient_evidence"))
    reader = SnapshotReader(directory)
    rows = [diagnose_case(reader, "local-lab-001", method, ScriptedModel([refusal, refusal]))
            for method in ("B0-local", "B1", "B2")]
    assert [row["method"] for row in rows] == ["B0-local", "B1", "B2"]
    assert {row["case_id"] for row in rows} == {"local-lab-001"}
    assert all(row["report"]["status"] == "insufficient_evidence" for row in rows)
