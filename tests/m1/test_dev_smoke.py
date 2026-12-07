import json

import pytest

from sre_agent.domain.models import TimeWindow
from sre_agent.tools.public_data import export_case


def test_smoke_uses_one_dev_case_two_profiles_and_stops_on_existing_output(tmp_path):
    from sre_agent.evaluation.dev_smoke import run_smoke

    root = tmp_path / "observations"
    export_case(tmp_path, root, "public-dev-001", TimeWindow(start=1705348800, end=1705348920), ["frontend"])
    output = tmp_path / "trial"
    summary = run_smoke(root, output)
    assert summary["live"] is False and summary["case_id"] == "public-dev-001"
    assert set(summary["methods"]) == {"B1", "B2"}
    assert summary["budget"]["input_tokens"] == 24000
    assert summary["budget"]["generation_requests"] == 2
    assert summary["ready"] and summary["actual_model_attempts"] <= 4
    before = (output / "summary.json").read_bytes()
    with pytest.raises(FileExistsError):
        run_smoke(root, output)
    assert (output / "summary.json").read_bytes() == before
    path = root / "manifest.json"
    path.write_text(json.dumps(json.loads(path.read_bytes()) | {"split": "test"}))
    with pytest.raises(ValueError, match="development"):
        run_smoke(root, tmp_path / "forbidden")
    assert not (tmp_path / "forbidden").exists()


def test_smoke_stops_after_b1_failure_without_spending_on_b2(tmp_path, monkeypatch):
    from sre_agent.evaluation import dev_smoke

    root = tmp_path / "observations"
    export_case(tmp_path, root, "public-dev-001", TimeWindow(start=1705348800, end=1705348920), ["frontend"])
    calls = []

    def failed(*args):
        calls.append(args[6]["strategy"])
        return {"status": "failed", "stop_reason": "protocol_error", "actual_model_attempts": 2,
                "input_tokens": 100, "output_tokens": 40, "unknown_usage_attempts": 0}

    monkeypatch.setattr(dev_smoke, "_run_case", failed)
    summary = dev_smoke.run_smoke(root, tmp_path / "trial")
    assert calls == ["B1"] and not summary["ready"]
    assert summary["skipped_methods"] == ["B2"]
    assert not (tmp_path / "trial/B2.json").exists()
