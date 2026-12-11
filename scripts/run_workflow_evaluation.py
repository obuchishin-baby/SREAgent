"""Validate a frozen evaluation batch before any model or observation access."""

import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from sre_agent.evaluation.workflow_acceptance import (
    RunArtifact, WorkflowProtocol, validate_protocol, score_contracts,
)


def frozen_run_cost(protocol: WorkflowProtocol, usage: dict) -> float:
    return ((usage["input_tokens"] * protocol.input_usd_per_million +
             usage["output_tokens"] * protocol.output_usd_per_million) / 1_000_000)


def prepare_evaluation(protocol: WorkflowProtocol, output: Path) -> dict:
    check = validate_protocol(protocol)
    status = {"status": "ready" if check.ready else "not_run", "ready": check.ready,
              "reasons": list(check.reasons), "protocol_version": protocol.version,
              "planned_positions": len(protocol.positions)}
    output.mkdir(parents=True, exist_ok=True)
    (output / "readiness.json").write_text(json.dumps(status, indent=2, ensure_ascii=False)
                                            + "\n", encoding="utf-8")
    return status


def execute_protocol(protocol: WorkflowProtocol, output: Path, run_one) -> dict:
    """Execute only preauthorized positions; never open the independent answer tree."""
    if (output / "results.jsonl").exists() or any(
            (output / item.location).exists() for item in protocol.positions):
        raise FileExistsError("frozen evaluation output already exists")
    status = prepare_evaluation(protocol, output)
    if not status["ready"]:
        return status
    groups = {group.group_id: group for group in protocol.acceptance_groups}
    arms = {arm.method: arm for arm in protocol.arms}
    spent = 0.0
    completed = 0
    results = output / "results.jsonl"
    with results.open("w", encoding="utf-8", newline="\n") as stream:
        for position in protocol.positions:
            target = (output / position.location).resolve()
            if not target.is_relative_to(output.resolve()) or target == output.resolve():
                raise ValueError("position path escapes evaluation output")
            try:
                artifact = run_one(position, groups[position.group_id], arms[position.method])
            except Exception:
                status = status | {"status": "run_failed", "observed_positions": completed,
                                   "failed_position": position.location, "spent_usd": spent}
                break
            if not isinstance(artifact, RunArtifact) or (
                    artifact.group_id, artifact.method, artifact.repeat) != (
                        position.group_id, position.method, position.repeat):
                raise ValueError("runner returned an artifact for another frozen position")
            unknown_usage = score_contracts((artifact,)).unverified_model_usage > 0
            charge = artifact.cost_usd
            if charge is None and not unknown_usage:
                charge = frozen_run_cost(protocol, {"input_tokens": artifact.input_tokens,
                    "output_tokens": artifact.output_tokens})
                artifact = artifact.model_copy(update={"cost_usd": charge})
            spent += charge or 0.0
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(artifact.model_dump_json(indent=2) + "\n", encoding="utf-8")
            stream.write(artifact.model_dump_json() + "\n")
            completed += 1
            if unknown_usage or spent > protocol.max_cost_usd:
                status = status | {"status": "stopped_unknown_usage" if unknown_usage else "stopped_cost_cap",
                                   "observed_positions": completed, "spent_usd": spent}
                break
        else:
            status = status | {"status": "completed", "observed_positions": completed,
                               "spent_usd": spent}
    (output / "readiness.json").write_text(json.dumps(status, indent=2, ensure_ascii=False)
                                            + "\n", encoding="utf-8")
    return status


def _snapshot_fingerprint(root: Path) -> str:
    root = root.resolve()
    digest = sha256()
    files = [root / "manifest.json", *sorted(root.rglob("*.jsonl"))]
    for path in files:
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise ValueError("observation file escapes frozen root")
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        with resolved.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
    return digest.hexdigest()


def assert_arm_runtime(arm, bundle):
    if (bundle.policy is None or arm.policy_version != bundle.policy.version
            or arm.analyzer_version != bundle.policy.version):
        raise ValueError("frozen policy/analyzer version differs from trusted runtime")
    if arm.context_version != bundle.estimator_version:
        raise ValueError("frozen context version differs from trusted runtime")
    advertised = {item["function"]["name"] for item in bundle.tools.schemas()}
    if advertised != set(arm.allowed_tools):
        raise ValueError("frozen tool catalog differs from trusted runtime")


def _live_runner(protocol: WorkflowProtocol):
    """Bind the shared evaluation entry only after the protocol and cost cap pass."""
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel
    from sre_agent.agent.runtime import RuntimeConfig, build_runtime
    from sre_agent.domain.models import RunContext, RunInput, TimeWindow
    from sre_agent.evaluation.public_batch import _run_case
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.snapshots import SnapshotReader

    root = Path(protocol.observation_root)
    fingerprint = _snapshot_fingerprint(root)
    if any(arm.source_fingerprint != fingerprint for arm in protocol.arms):
        raise ValueError("frozen observation fingerprint mismatch")
    reader = SnapshotReader(root)
    config = replace(DeepSeekConfig.from_env(), propagation=reader.source == "ops-lite-telemetry-v1")
    model_descriptor = {"model": config.model, "timeout_seconds": config.timeout_seconds,
                        "output_token_limit": config.output_token_limit,
                        "propagation": config.propagation}
    model_fingerprint = sha256(json.dumps(model_descriptor, sort_keys=True).encode()).hexdigest()
    if any(arm.model_fingerprint != model_fingerprint for arm in protocol.arms):
        raise ValueError("frozen model fingerprint mismatch")
    for group in protocol.acceptance_groups:
        case = reader.cases[group.case_id]
        for arm in protocol.arms:
            scope = RunContext(run_id=f"preflight:{group.group_id}:{arm.method}",
                request=RunInput(alert=group.alert, alert_service=group.alert_service,
                    window_start=case["window"]["start"], window_end=case["window"]["end"]),
                dataset_snapshot_id=group.case_id, allowed_services=case["allowed_services"],
                software_version=group.prompt_version, budget=arm.budget)
            bundle = build_runtime(scope, reader, EvidenceLedger(), RuntimeConfig(
                version="business-investigation-v1", source_version=reader.source,
                prompt_version=group.prompt_version, strategy="B2-coverage",
                budget=arm.budget, guide_mode="off", schedule=arm.schedule))
            assert_arm_runtime(arm, bundle)

    def run_one(position, group, arm):
        started = monotonic()
        row = _run_case({"alert": group.alert, "alert_service": group.alert_service,
            "prompt_version": group.prompt_version}, reader, DeepSeekModel(config), arm.budget,
            group.case_id, f"{group.group_id}:{arm.method}:{position.repeat}",
            {"strategy": "B2-coverage", "knowledge_mode": "off", "knowledge_version": None,
             "runtime_version": "business-investigation-v1", "guide_mode": arm.guide_mode,
             "schedule": arm.schedule}, None)
        return RunArtifact(run_id=f"{group.group_id}:{arm.method}:{position.repeat}",
            source=reader.source, fingerprint=fingerprint, group_id=group.group_id,
            method=arm.method, repeat=position.repeat,
            allowed_services=tuple(reader.cases[group.case_id]["allowed_services"]),
            authorized_window=TimeWindow.model_validate(reader.cases[group.case_id]["window"]),
            allowed_tools=arm.allowed_tools, budget=arm.budget,
            events=tuple(row["events"]), evidence=tuple(row["evidence"]),
            receipts=tuple(row["query_receipts"]), tool_attempts=row["tool_attempts"],
            model_attempts=row["actual_model_attempts"], input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"], stop_reason=row["stop_reason"],
            elapsed_seconds=monotonic() - started, report=row["report"])

    return run_one


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    protocol = WorkflowProtocol.model_validate_json(args.protocol.read_text(encoding="utf-8"))
    status = prepare_evaluation(protocol, args.output)
    if status["ready"]:
        status = execute_protocol(protocol, args.output, _live_runner(protocol))
    print(json.dumps(status, ensure_ascii=False))


if __name__ == "__main__":
    main()
