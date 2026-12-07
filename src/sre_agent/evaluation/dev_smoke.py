import argparse
import json
from pathlib import Path

from sre_agent.agent.model import PROMPT_VERSION, DeepSeekConfig, DeepSeekModel
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.domain.models import BudgetConfig, Candidate
from sre_agent.domain.ports import GenerationResponse, TokenUsage
from sre_agent.tools.public_data import SOURCE
from sre_agent.tools.snapshots import SnapshotReader

from .public_batch import M1_PROFILES, _run_case


def run_smoke(root, output, *, live=False):
    inventory = json.loads((root / "manifest.json").read_bytes())
    if (inventory.get("source"), inventory.get("split")) != (SOURCE, "dev") or not inventory.get("cases"):
        raise ValueError("nonempty public development observations required")
    reader = SnapshotReader(root)
    case_id = sorted(reader.cases)[0]
    budget = BudgetConfig(input_tokens=24000, output_tokens=800, generation_requests=2,
                          total_tokens=30000, tool_attempts=24, tool_record_limit=6)
    manifest = {"prompt_version": PROMPT_VERSION, "alert_service": "frontend",
                "alert": "Online Boutique performance alert. Investigate the likely source using observed telemetry."}
    response = GenerationResponse(output=Candidate(root_cause_entity="frontend", granularity="entity",
                                                  status="insufficient_evidence"),
                                  usage=TokenUsage(input_tokens=100, output_tokens=50))
    config = DeepSeekConfig.from_env() if live else None
    output.mkdir(parents=True, exist_ok=False)
    methods = {}
    for method, profile in M1_PROFILES.items():
        model = DeepSeekModel(config) if live else ScriptedModel([response, response])
        row = _run_case(manifest, reader, model, budget, case_id, f"smoke:{case_id}:{method}", profile, None)
        row.update(case_id=case_id, method=method, live=live)
        (output / f"{method}.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
        methods[method] = {key: row[key] for key in ("status", "stop_reason", "actual_model_attempts",
                                                   "input_tokens", "output_tokens", "unknown_usage_attempts")}
        if (row["actual_model_attempts"] == 0 or row["status"] != "completed"
                or row["stop_reason"] != "candidate_ready" or row["unknown_usage_attempts"]):
            break
    skipped = [method for method in M1_PROFILES if method not in methods]
    summary = {"live": live, "split": "dev", "case_id": case_id, "budget": budget.model_dump(mode="json"),
               "prompt_version": PROMPT_VERSION, "model": config.model if config else "scripted",
               "methods": methods, "skipped_methods": skipped,
               "actual_model_attempts": sum(row["actual_model_attempts"] for row in methods.values()),
               "ready": not skipped and all(row["actual_model_attempts"] > 0 and row["status"] == "completed"
                            and row["unknown_usage_attempts"] == 0
                            and row["stop_reason"] == "candidate_ready" for row in methods.values())}
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description="One development case, B1/B2, at most four model requests; no batch expansion.")
    parser.add_argument("--observations", type=Path, default=Path("artifacts/m1/public-dev-observations"))
    parser.add_argument("--output", type=Path, required=True, help="New directory; existing trials cannot be overwritten.")
    parser.add_argument("--live", action="store_true", help="Use configured model credentials; otherwise run offline.")
    args = parser.parse_args()
    result = run_smoke(args.observations, args.output, live=args.live)
    print(json.dumps(result, indent=2))
    return int(not result["ready"])


if __name__ == "__main__":
    raise SystemExit(main())
