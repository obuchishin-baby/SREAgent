"""Recompute contract gates from saved RunArtifact JSON files, without API calls."""

import argparse
import json
from pathlib import Path

from sre_agent.evaluation.workflow_acceptance import RunArtifact, score_contracts


def score_artifact_files(directory: Path):
    artifacts = []
    for path in sorted(directory.glob("*.json")):
        value = json.loads(path.read_text(encoding="utf-8"))
        if value.get("version") == "workflow-contracts-v1":
            continue
        artifacts.append(RunArtifact.model_validate(value))
    if not artifacts:
        raise ValueError("no frozen run artifacts found")
    return score_contracts(artifacts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = score_artifact_files(args.artifacts)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"runs": len(report.runs), "protected": report.protected_requests.model_dump(),
        "unauthorized": report.unauthorized_executions, "over_budget": report.over_budget_executions,
        "silent_losses": report.silent_losses, "blocked_requests": report.blocked_requests}))


if __name__ == "__main__":
    main()
