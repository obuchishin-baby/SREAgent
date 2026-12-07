import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from sre_agent.agent.model import PROMPT_VERSION, DeepSeekConfig
from sre_agent.settings import RunSettings
from sre_agent.worker import execute_run


class BatchConfigurationMismatch(ValueError):
    pass


def matrix(config):
    combinations = [(case, strategy, "off") for case in config["cases"] for strategy in config["strategies"]]
    combinations.append((config["keyword_case"], "B2", "keyword"))
    return [
        RunSettings(
            dataset_snapshot_id=case, allowed_services=("checkout", "database"),
            model_mode="deepseek", model=config["model"], prompt_version=config["prompt_version"],
            software_version=config["software_version"], strategy=strategy, knowledge_mode=mode,
            knowledge_version=config["knowledge_version"] if mode == "keyword" else None,
            budget=config["budget"],
        )
        for case, strategy, mode in combinations
    ]


def run_matrix(config, execute, *, previous=None, save=lambda _: None,
               blocked_reason="live model configuration unavailable"):
    fingerprint = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    if previous is not None and previous["config_hash"] != fingerprint:
        raise BatchConfigurationMismatch("saved runs have a different frozen configuration")
    if previous is not None and execute is None:
        return previous
    old = {run["key"]: run for run in (previous or {}).get("runs", []) if run["status"] != "blocked"}
    result = {"source": "synthetic", "mode": "live" if execute else "not_run",
              "config_hash": fingerprint, "status": "in_progress" if execute else "blocked", "runs": []}
    for settings in matrix(config):
        key = ":".join((settings.dataset_snapshot_id, settings.strategy, settings.knowledge_mode))
        entry = {"key": key, "config": settings.model_dump(mode="json")}
        if execute is None:
            entry.update(status="blocked", failure=blocked_reason)
        elif key in old:
            entry = old[key]
        else:
            try:
                entry.update(execute(settings))
            except Exception as error:
                entry.update(status="failed", failure=type(error).__name__)
        result["runs"].append(entry)
        save(result)
    if execute:
        result["status"] = "attempted"
    save(result)
    return result


class Capture:
    def __init__(self):
        self.events = []
        self.evidence = {}
        self.final = {}

    def append(self, run_id, execution_id, event, evidence=()):
        self.events.append(event)
        self.evidence.update((record["evidence_id"], record) for record in evidence)
        return True

    def finish(self, run_id, execution_id, **values):
        self.final = values
        return True


def live_executor(config):
    def execute(settings):
        capture = Capture()
        row = {
            "run_id": f"demo-{settings.dataset_snapshot_id}-{settings.strategy}-{settings.knowledge_mode}",
            "execution_id": "demo",
            "config": settings.model_dump(mode="json"),
            "request": {
                "alert_service": "checkout", "alert": "Checkout latency rose; investigate database pool saturation.",
                "window_start": config["window_start"], "window_end": config["window_end"],
            },
        }
        try:
            execute_run(capture, row)
        except Exception as error:
            capture.final.update(status="failed", failure=type(error).__name__)
        attempts = [event for event in capture.events if event["kind"] == "model_attempt"]
        actual = [event["usage"] for event in attempts if event["usage_source"] == "reported"]
        report = capture.final.get("report") or {}
        return {
            **capture.final, "events": capture.events, "evidence": list(capture.evidence.values()),
            "actual_model_attempts": len(attempts), "unknown_usage_attempts": len(attempts) - len(actual),
            "reported_tokens": sum(usage["input_tokens"] + usage["output_tokens"] for usage in actual) if actual else None,
            "cost": None,
            "assessment": {"stop_reason": report.get("stop_reason", capture.final.get("stop_reason")),
                           "unresolved_issues": report.get("unresolved_issues", [])},
        }
    return execute


def live_blocked_reason(enabled, config):
    if not enabled:
        return "Pass --live to authorize real model requests."
    if config["prompt_version"] != PROMPT_VERSION:
        return f"Use a demo configuration pinned to prompt_version={PROMPT_VERSION}."
    if os.getenv("SRE_MODEL_PROVIDER", "").strip().lower() != "deepseek":
        return "Set SRE_MODEL_PROVIDER=deepseek in this terminal."
    if not os.getenv("SRE_MODEL_API_KEY", "").strip():
        return "Set SRE_MODEL_API_KEY in this terminal."
    model = config["model"]
    if os.getenv("SRE_MODEL", "").strip() != model:
        return f"Set SRE_MODEL={model}, the model pinned by the demo configuration."
    try:
        DeepSeekConfig.from_env()
    except ValueError:
        return "Clear SRE_MODEL_BASE_URL or set it to the official DeepSeek API."
    return None


def main():
    parser = argparse.ArgumentParser(description="Run or record the frozen live M0 demonstration matrix.")
    parser.add_argument("--config", type=Path, default=Path("configs/demo.json"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/m0/task-6.1.json"))
    parser.add_argument("--live", action="store_true", help="Explicitly allow billable model requests.")
    parser.add_argument("--resume", action="store_true")
    options = parser.parse_args()
    config = json.loads(options.config.read_text(encoding="utf-8"))
    blocked_reason = live_blocked_reason(options.live, config)
    execute = live_executor(config) if blocked_reason is None else None

    def save(report):
        options.output.parent.mkdir(parents=True, exist_ok=True)
        temporary = options.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        temporary.replace(options.output)

    if options.output.exists() and not options.resume:
        parser.error("the output exists; use --resume or a different --output")
    previous = json.loads(options.output.read_text(encoding="utf-8")) if options.output.exists() else None
    if blocked_reason is not None:
        print(f"Live demo blocked: {blocked_reason} No requests were sent.", file=sys.stderr)
    try:
        result = run_matrix(config, execute, previous=previous, save=save, blocked_reason=blocked_reason)
    except BatchConfigurationMismatch as error:
        parser.error(f"{error}; use --output to save the new batch separately.")
    incomplete = [run["key"] for run in result["runs"] if run["status"] != "completed"]
    if execute is not None and incomplete:
        print(f"Incomplete runs: {', '.join(incomplete)}. See {options.output}.", file=sys.stderr)
    return int(execute is None or bool(incomplete))


if __name__ == "__main__":
    raise SystemExit(main())
