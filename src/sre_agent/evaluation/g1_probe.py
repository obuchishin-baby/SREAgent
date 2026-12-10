"""Read-only G1 probe for the project runtime image; never calls a model API."""

import argparse
import json
from pathlib import Path

from sre_agent.domain.models import BudgetConfig, Candidate, RunContext, RunInput
from sre_agent.domain.ports import GenerationResponse, TokenUsage
from sre_agent.evaluation.public_batch import _run_case
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry
from sre_agent.tools.snapshots import SnapshotReader


class ProbeModel:
    def __init__(self):
        self.requests = 0

    def generate(self, messages, schemas, max_tokens):
        self.requests += 1
        return GenerationResponse(
            output=Candidate(root_cause_entity="ts-auth-service", granularity="entity",
                             status="insufficient_evidence", gaps=["support unavailable"]),
            usage=TokenUsage(input_tokens=100, output_tokens=20),
        )


def probe(observations: Path) -> dict:
    case_id = "external-201"
    reader = SnapshotReader(observations)
    case = reader.cases[case_id]
    budget = BudgetConfig(input_tokens=24_000)
    context = RunContext(
        run_id="g1-probe", dataset_snapshot_id=case_id, software_version="ops-lite-v2",
        allowed_services=case["allowed_services"], budget=budget,
        request=RunInput(alert="errors", alert_service="ts-ui-dashboard",
                         window_start=case["window"]["start"],
                         window_end=case["window"]["end"]),
    )
    prepared = reader.prepare_traces(case_id, timeout=90)
    if prepared["status"] != "ok" or prepared["records"] != 183721:
        raise RuntimeError(f"trace index failed: {prepared['status']}")
    tools = ToolRegistry(context, reader, ledger=EvidenceLedger(), ranked=True, followup=True,
                         semantic_metrics=True, trace_pairs_v2=True)
    schemas = {schema["function"]["name"] for schema in tools.schemas()}
    if "query_trace_pairs" not in schemas or "read_evidence" not in schemas:
        raise RuntimeError("runtime tool schema is incomplete")
    result = tools.dispatch("query_trace_pairs", {
        "caller": "ts-ui-dashboard", "callee": "ts-auth-service", "phase": "both",
        "window_start": context.request.window_start.isoformat(),
        "window_end": context.request.window_end.isoformat(),
    })
    if result.status != "ok" or len(result.records) != 4:
        raise RuntimeError(f"exact trace query failed: {result.status}")
    if any(tools.dispatch("read_evidence", {"evidence_id": ref}).records != (record,)
           for ref, record in zip(result.evidence_ids, result.records, strict=True)):
        raise RuntimeError("source record readback failed")
    model = ProbeModel()
    row = _run_case(
        {"alert_service": "ts-ui-dashboard", "alert": "errors", "prompt_version": "ops-lite-v2"},
        SnapshotReader(observations), model, budget, case_id, "g1-probe",
        {"strategy": "B2-coverage", "knowledge_mode": "off", "knowledge_version": None,
         "runtime_version": "evidence-loop-v1"}, None,
    )
    inputs = [event for event in row["events"] if event["kind"] == "model_input"]
    phases = [event["phase"] for event in inputs]
    if row["status"] != "completed" or row["stop_reason"] != "candidate_ready" or phases != ["COLLECT", "VERIFY"]:
        raise RuntimeError(f"request construction failed: {row['stop_reason']}, {phases}")
    return {"status": "ok", "case": case_id, "index_records": prepared["records"],
            "trace_sha256": prepared["sha256"], "exact_query_records": len(result.records),
            "tool_schemas": len(schemas), "request_phases": phases,
            "request_estimates": [sum(event["input_estimate_components"].values()) for event in inputs],
            "model_api_calls": 0}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--observations", type=Path, default=Path("/eval/observations"))
    args = parser.parse_args()
    print(json.dumps(probe(args.observations), sort_keys=True))


if __name__ == "__main__":
    main()
