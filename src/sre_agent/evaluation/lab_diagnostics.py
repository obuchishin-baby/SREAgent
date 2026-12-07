import argparse
import json
from pathlib import Path
from time import perf_counter

from fastapi.encoders import jsonable_encoder

from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel
from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.runner import InvestigationRunner
from sre_agent.agent.strategies import DynamicStrategy, FixedStrategy
from sre_agent.domain.models import BudgetConfig, RunContext, RunInput
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry
from sre_agent.tools.snapshots import SnapshotReader

from .baselines import local_rules
from .lab_observations import export_lab


METHODS = ("B0-local", "B1", "B2")


def diagnose_case(reader, case_id, method, model=None, *, budget=None, evidence_review=False):
    if method not in METHODS or not case_id.startswith("local-lab-"):
        raise ValueError("invalid method or non-lab case")
    started = perf_counter()
    case = reader.cases[case_id]
    context = RunContext(
        run_id=f"{case_id}:{method}", dataset_snapshot_id=case_id, software_version="local-lab-v1",
        allowed_services=case["allowed_services"],
        budget=budget if budget is not None else BudgetConfig(generation_requests=6, total_tokens=40000),
        request=RunInput(alert_service="checkout", alert="Check database performance and connection availability.",
                         window_start=case["window"]["start"], window_end=case["window"]["end"]),
    )
    if method == "B0-local":
        report = local_rules(context, reader, "database")
        result = {"status": "completed", "report": report, "actual_model_attempts": 0}
    else:
        ledger = EvidenceLedger()
        tools = ToolRegistry(context, reader, ledger=ledger)
        publisher = ReportPublisher(ledger)
        strategy = FixedStrategy("database") if method == "B1" else DynamicStrategy()
        reviewer = None
        if evidence_review:
            from sre_agent.agent.review import review_candidate
            reviewer = lambda ctx, candidate, results: review_candidate(ctx, candidate, ledger, results)
        outcome = InvestigationRunner(context, tools, model, publisher, reviewer=reviewer).run(strategy)
        result = {"status": outcome.status, "report": outcome.final_report, "raw_candidate": outcome.raw_candidate,
                  "events": outcome.events, "validation": publisher.last_validation, "stop_reason": outcome.stop_reason,
                  "model_attempts": outcome.model_attempts, "actual_model_attempts": len(outcome.model_attempts)}
    return jsonable_encoder(result | {"case_id": case_id, "method": method, "elapsed_seconds": perf_counter() - started})


def main():
    parser = argparse.ArgumentParser(description="Diagnose anonymous snapshots from the real local PostgreSQL lab.")
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true", help="Run B1 and B2 using the configured DeepSeek model.")
    args = parser.parse_args()
    model = DeepSeekModel(DeepSeekConfig.from_env()) if args.live else None
    mapping = export_lab(args.capture, args.output / "observations")
    reader = SnapshotReader(args.output / "observations")
    (args.output / "phase_mapping.json").write_text(json.dumps(mapping, indent=2), encoding="utf-8")
    with (args.output / "results.jsonl").open("x", encoding="utf-8") as stream:
        for case_id in reader.cases:
            for method in METHODS if args.live else ("B0-local",):
                try:
                    row = diagnose_case(reader, case_id, method, model)
                except Exception as error:
                    row = {"case_id": case_id, "method": method, "status": "failed", "failure": type(error).__name__}
                stream.write(json.dumps(row, allow_nan=False) + "\n")
                stream.flush()
                print(case_id, method, row["status"], (row.get("report") or {}).get("status"), flush=True)


if __name__ == "__main__":
    main()
