import json

import pytest

from sre_agent.agent.model import PROMPT_VERSION
from sre_agent.domain.models import TimeWindow
from sre_agent.tools.public_data import export_case


def test_preflight_distinguishes_pre_call_stop_from_model_dispatch(tmp_path):
    from sre_agent.evaluation.b1_preflight import rehearse

    root = tmp_path / "observations"
    export_case(tmp_path, root, "public-dev-001", TimeWindow(start=1705348800, end=1705348920), ["frontend"])
    manifest = {"prompt_version": PROMPT_VERSION, "alert_service": "frontend", "alert": "latency", "budget": {}}
    normal = rehearse(root, manifest)
    assert normal["cases"][0]["model_reached"] and normal["ready"] and normal["live_model_calls"] == 0
    stopped = rehearse(root, manifest, input_limit=1)
    assert not stopped["ready"] and stopped["cases"][0]["stop_reason"] == "context_limit"
    assert manifest["budget"] == {}
    path = root / "manifest.json"
    contents = json.loads(path.read_bytes())
    path.write_text(json.dumps(contents | {"split": "test"}))
    with pytest.raises(ValueError, match="development"):
        rehearse(root, manifest)
