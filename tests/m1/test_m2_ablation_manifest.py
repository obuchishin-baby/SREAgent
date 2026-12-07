import json
from importlib.util import find_spec
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_m2_ablation_uses_only_the_preselected_cases_and_all_repetitions():
    assert find_spec("sre_agent.evaluation.ablation"), "repeated M2 manifest generation is missing"
    from sre_agent.evaluation.ablation import freeze_ablation

    source = json.loads((ROOT / "evaluation/public/run_manifest.json").read_text(encoding="utf-8"))
    manifest = freeze_ablation(source, ROOT / "knowledge")
    assert manifest["cases"] == source["m2_subset"]
    assert set(manifest["methods"]) == {"B1", "B2", "B3-keyword", "B3-hybrid"}
    assert len(set(manifest["slots"])) == len(source["m2_subset"]) * 4 * 3
    assert manifest["methods"]["B3-keyword"]["knowledge_version"] == manifest["methods"]["B3-hybrid"]["knowledge_version"]
    assert manifest["observation_files"] == source["observation_files"]
