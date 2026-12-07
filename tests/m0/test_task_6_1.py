import json
import runpy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_live_matrix_is_fixed_and_retains_failed_or_blocked_runs():
    path = ROOT / "scripts/demo_live.py"
    assert path.is_file(), "live demo entrypoint is missing"
    demo = runpy.run_path(str(path))
    config = json.loads((ROOT / "configs/demo.json").read_text(encoding="utf-8"))
    matrix = demo["matrix"](config)
    assert [(item.dataset_snapshot_id, item.strategy) for item in matrix[:6]] == [
        (case, strategy) for case in ("dev-001", "dev-002", "dev-003") for strategy in ("B1", "B2")
    ]
    assert matrix[-1].knowledge_mode == "keyword" and len(matrix) == 7
    calls = []

    def execute(item):
        calls.append(item)
        if len(calls) == 2:
            raise TimeoutError
        return {"status": "completed", "report": {"status": "insufficient_evidence"}}

    report = demo["run_matrix"](config, execute)
    assert len(report["runs"]) == 7
    assert report["runs"][1]["status"] == "failed"
    assert report["runs"][1]["failure"] == "TimeoutError"
    blocked = demo["run_matrix"](config, None)
    assert blocked["status"] == "blocked"
    assert all(item["status"] == "blocked" for item in blocked["runs"])


@pytest.mark.parametrize(("settings", "expected"), [
    ({"SRE_MODEL_PROVIDER": "deepseek", "SRE_MODEL": "deepseek-flash"}, "SRE_MODEL_API_KEY"),
    ({"SRE_MODEL_PROVIDER": "deepseek", "SRE_MODEL_API_KEY": "not-a-real-key"}, "SRE_MODEL"),
    ({"SRE_MODEL_PROVIDER": "deepseek", "SRE_MODEL_API_KEY": "not-a-real-key", "SRE_MODEL": "other-model"},
     "deepseek-flash"),
    ({"SRE_MODEL_PROVIDER": "openai"}, "SRE_MODEL_PROVIDER"),
    ({"SRE_MODEL_PROVIDER": "deepseek", "SRE_MODEL_API_KEY": "not-a-real-key", "SRE_MODEL": "deepseek-flash",
      "SRE_MODEL_BASE_URL": "https://wrong.example/private"}, "SRE_MODEL_BASE_URL"),
])
def test_blocked_resume_explains_why_without_overwriting_report(monkeypatch, capsys, tmp_path, settings, expected):
    script = ROOT / "scripts/demo_live.py"
    config_path = ROOT / "configs/demo.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    demo = runpy.run_path(str(script))
    output = tmp_path / "previous.json"
    before = json.dumps(demo["run_matrix"](config, None))
    output.write_text(before, encoding="utf-8")
    for name in ("SRE_MODEL_API_KEY", "SRE_MODEL_PROVIDER", "SRE_MODEL", "SRE_MODEL_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", [str(script), "--live", "--resume", "--config", str(config_path),
                                      "--output", str(output)])
    assert demo["main"]() == 1
    stderr = capsys.readouterr().err
    assert expected in stderr
    assert "not-a-real-key" not in stderr and "wrong.example" not in stderr
    assert output.read_text(encoding="utf-8") == before


def test_new_prompt_cannot_resume_an_older_live_batch(monkeypatch, capsys, tmp_path):
    script = ROOT / "scripts/demo_live.py"
    config_path = ROOT / "configs/demo.json"
    current = json.loads(config_path.read_text(encoding="utf-8"))
    historical = current | {"prompt_version": "m0-v1"}
    demo = runpy.run_path(str(script))
    output = tmp_path / "prior.json"
    previous = json.dumps(demo["run_matrix"](historical, None))
    output.write_text(previous, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(script), "--resume", "--config", str(config_path),
                                      "--output", str(output)])

    with pytest.raises(SystemExit) as failure:
        demo["main"]()
    assert failure.value.code == 2
    stderr = capsys.readouterr().err
    assert "frozen configuration" in stderr and "--output" in stderr
    assert output.read_text(encoding="utf-8") == previous
