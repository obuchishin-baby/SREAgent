import argparse
import json
from pathlib import Path

from sre_agent.agent.model import PROMPT_VERSION
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.domain.models import BudgetConfig, Candidate
from sre_agent.domain.ports import GenerationResponse
from sre_agent.tools.public_data import SOURCE
from sre_agent.tools.snapshots import SnapshotReader

from .public_batch import M1_PROFILES, _run_case


def rehearse(root, manifest, *, input_limit=None):
    inventory = json.loads((root / "manifest.json").read_bytes())
    if (inventory.get("source"), inventory.get("split")) != (SOURCE, "dev") or not inventory.get("cases"):
        raise ValueError("nonempty public development observations required")
    if manifest["prompt_version"] != PROMPT_VERSION:
        raise ValueError("unsupported frozen prompt")
    settings = dict(manifest["budget"])
    if input_limit is not None:
        settings["input_tokens"] = input_limit
    budget = BudgetConfig.model_validate(settings)
    reader = SnapshotReader(root)
    response = GenerationResponse(output=Candidate(root_cause_entity=manifest["alert_service"],
                                                  granularity="entity", status="insufficient_evidence"))
    cases = []
    for case_id in reader.cases:
        probe = ScriptedModel([response])
        row = _run_case(manifest, reader, probe, budget, case_id, f"dev-probe:{case_id}", M1_PROFILES["B1"], None)
        cases.append({"case_id": case_id, "model_reached": probe.remaining == 0, "stop_reason": row["stop_reason"],
                      "tool_attempts": row["tool_attempts"]})
    return {"split": "dev", "input_limit": budget.input_tokens, "live_model_calls": 0, "cases": cases,
            "ready": all(case["model_reached"] for case in cases)}


def main():
    parser = argparse.ArgumentParser(description="Rehearse B1 model dispatch on development snapshots without a provider.")
    parser.add_argument("--observations", type=Path, default=Path("artifacts/m1/public-dev-observations"))
    parser.add_argument("--manifest", type=Path, default=Path("evaluation/public/run_manifest.json"))
    parser.add_argument("--input-limit", type=int, help="Trial limit in memory only; never changes the frozen manifest.")
    args = parser.parse_args()
    report = rehearse(args.observations, json.loads(args.manifest.read_bytes()), input_limit=args.input_limit)
    print(json.dumps(report, indent=2))
    return int(not report["ready"])


if __name__ == "__main__":
    raise SystemExit(main())
