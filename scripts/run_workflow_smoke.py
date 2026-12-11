"""Run one bounded DeepSeek workflow smoke; this does not score independent effects."""

import argparse
import json
import os
from pathlib import Path

from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel
from sre_agent.domain.models import BudgetConfig
from sre_agent.evaluation.public_batch import _run_case
from sre_agent.tools.snapshots import SnapshotReader


def credential_environment(path: Path | None):
    values = dict(os.environ)
    if path is not None:
        allowed = {"SRE_MODEL_API_KEY", "SRE_MODEL", "SRE_MODEL_PROVIDER", "SRE_MODEL_BASE_URL"}
        for raw in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if separator and key.strip() in allowed:
                values[key.strip()] = value.strip().strip("\"'")
    return values


def run_smoke(observations, case_id, alert_service, prompt_version, output, *, live=False,
              environment=None, model_factory=DeepSeekModel):
    output = Path(output)
    if (output / "result.json").exists() or (output / "started.json").exists():
        raise FileExistsError("smoke result already exists; use a new output directory")
    values = dict(os.environ if environment is None else environment)
    reason = ("live_opt_in_required" if not live else
              "SRE_MODEL_API_KEY_required" if not values.get("SRE_MODEL_API_KEY", "").strip() else None)
    output.mkdir(parents=True, exist_ok=True)
    if reason:
        status = {"status": "not_run", "reason": reason, "actual_model_attempts": 0}
        (output / "readiness.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
        return status
    if values.get("SRE_MODEL_PROVIDER", "deepseek").strip().lower() != "deepseek":
        raise ValueError("smoke requires the DeepSeek provider")
    if values.get("SRE_MODEL_BASE_URL", "").strip().rstrip("/") not in {
            "", "https://api.deepseek.com", "https://api.deepseek.com/beta"}:
        raise ValueError("smoke requires the official DeepSeek API")
    budget = BudgetConfig(generation_requests=2, tool_attempts=5, input_tokens=24_000,
        output_tokens=512, total_tokens=49_024, execution_seconds=120)
    config = DeepSeekConfig(model=values.get("SRE_MODEL", "deepseek-chat"),
        api_key=values["SRE_MODEL_API_KEY"], output_token_limit=budget.output_tokens,
        propagation=prompt_version.startswith("ops-lite-"))
    reader = SnapshotReader(Path(observations))
    if case_id not in reader.cases or alert_service not in reader.cases[case_id]["allowed_services"]:
        raise ValueError("smoke case or alert service is outside the snapshot scope")
    # Exclusive creation survives concurrent starts and interruptions after dispatch.
    with (output / "started.json").open("x", encoding="utf-8") as stream:
        json.dump({"status": "started", "usage_may_be_unknown_after_interruption": True,
                   "generation_request_limit": budget.generation_requests}, stream)
    model = model_factory(config)
    row = _run_case({"alert_service": alert_service, "alert": "Investigate the observed service errors and latency.",
        "prompt_version": prompt_version}, reader, model, budget, case_id, "workflow-live-smoke",
        {"strategy": "B2-coverage", "knowledge_mode": "off", "knowledge_version": None,
         "runtime_version": "business-investigation-v1", "guide_mode": "off"}, None)
    row.update(runtime_version="business-investigation-v1", provider="deepseek", model=config.model,
               budget=budget.model_dump(mode="json"), purpose="connectivity-and-workflow-smoke",
               independent_effect_evaluation=False)
    (output / "result.json").write_text(json.dumps(row, ensure_ascii=False, indent=2) + "\n",
                                        encoding="utf-8")
    status = {"status": row["status"], "stop_reason": row["stop_reason"],
        "actual_model_attempts": row["actual_model_attempts"], "tool_attempts": row["tool_attempts"],
        "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"],
        "unknown_usage_attempts": row["unknown_usage_attempts"], "independent_effect_evaluation": False}
    (output / "readiness.json").write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--alert-service", required=True)
    parser.add_argument("--prompt-version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    status = run_smoke(args.observations, args.case_id, args.alert_service, args.prompt_version,
        args.output, live=args.live, environment=credential_environment(args.env_file))
    print(json.dumps(status))


if __name__ == "__main__":
    main()
