"""Real-model smoke is opt-in, bounded, and keeps secrets out of saved artifacts."""

import json

import pytest

from test_business_runtime import CandidateModel
from test_runtime_profile import external_runtime


def test_smoke_requires_live_opt_in_and_a_key_before_creating_model(tmp_path):
    from scripts.run_workflow_smoke import run_smoke
    def forbidden(config):
        raise AssertionError("model must not be created")
    for live, env, name in ((False, {"SRE_MODEL_API_KEY": "secret"}, "disabled"),
                            (True, {}, "no-key")):
        status = run_smoke(tmp_path / "missing", "c", "edge", "ops-lite-v2", tmp_path / name,
                           live=live, environment=env, model_factory=forbidden)
        assert status["status"] == "not_run" and status["actual_model_attempts"] == 0


def test_smoke_uses_business_runtime_max_two_requests_and_never_saves_key(tmp_path):
    from scripts.run_workflow_smoke import run_smoke
    observations = tmp_path / "observations"
    observations.mkdir()
    external_runtime(observations)
    model = CandidateModel()
    output = tmp_path / "smoke"
    result = run_smoke(observations, "c", "edge", "ops-lite-v2", output, live=True,
        environment={"SRE_MODEL_API_KEY": "secret-value-never-save", "SRE_MODEL": "test-model"},
        model_factory=lambda config: model)
    assert 0 < result["actual_model_attempts"] == model.calls <= 2
    saved = json.loads((output / "result.json").read_text(encoding="utf-8"))
    assert saved["runtime_version"] == "business-investigation-v1"
    assert saved["budget"]["generation_requests"] == 2
    assert saved["report"] and saved["events"]
    assert all("secret-value-never-save" not in path.read_text(encoding="utf-8")
               for path in output.glob("*.json"))
    with pytest.raises(FileExistsError):
        run_smoke(observations, "c", "edge", "ops-lite-v2", output, live=True,
            environment={"SRE_MODEL_API_KEY": "secret"}, model_factory=lambda config: model)
    assert model.calls <= 2
