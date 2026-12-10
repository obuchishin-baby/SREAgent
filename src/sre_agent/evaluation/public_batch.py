import argparse
import json
import os
from pathlib import Path
from time import monotonic

from fastapi.encoders import jsonable_encoder

from sre_agent.agent.model import PROMPT_VERSION, DeepSeekConfig, DeepSeekModel
from sre_agent.agent.runner import InvestigationRunner
from sre_agent.agent.runtime import RuntimeConfig, build_runtime
from sre_agent.domain.models import BudgetConfig, RunContext, RunInput
from sre_agent.domain.ports import ToolAction
from sre_agent.knowledge.hybrid import HybridRunbookSearch
from sre_agent.knowledge.vector_index import PgVectorIndex
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.storage.workflow_events import WorkflowEventEncoder
from sre_agent.tools.runbooks import RunbookSearch
from sre_agent.tools.snapshots import SnapshotReader
from sre_agent.tools.metric_ranking import rank_metrics

from .batch_budget import BatchLedger, BudgetExceeded, Price
from .isolation import ROOT, check_boundary, read_frozen_manifest
from .labels import canonical_signal


M1_PROFILES = {
    "B1": {"strategy": "B1", "knowledge_mode": "off", "knowledge_version": None},
    "B2": {"strategy": "B2", "knowledge_mode": "off", "knowledge_version": None},
}
ABLATION_PROFILES = M1_PROFILES | {
    "B3-keyword": {"strategy": "B2", "knowledge_mode": "keyword", "knowledge_version": "m2-v1"},
    "B3-hybrid": {"strategy": "B2", "knowledge_mode": "hybrid", "knowledge_version": "m2-v1"},
}


def _run_case(manifest, reader, model, budget, case_id, slot, profile, knowledge_root):
    started = monotonic()
    case = reader.cases[case_id]
    preparation = {}
    if profile["strategy"] == "B2-coverage" and case["modalities"].get("traces") == "available":
        preparation = reader.prepare_traces(case_id, timeout=min(30, budget.execution_seconds))
    else:
        reader.clear_trace_indexes()
    alert_service = manifest["alert_service"]
    context = RunContext(
        run_id=slot, dataset_snapshot_id=case_id, software_version=manifest["prompt_version"],
        allowed_services=case["allowed_services"], budget=budget, knowledge_version=profile["knowledge_version"],
        request=RunInput(alert_service=alert_service, alert=manifest["alert"],
                         window_start=case["window"]["start"], window_end=case["window"]["end"]),
    )
    metric_preparation = {}
    if profile["strategy"] == "B2-coverage":
        metric_started = monotonic()
        prepare_budget = budget.model_copy(update={"tool_timeout_seconds": max(0, min(30, budget.execution_seconds-(metric_started-started)))})
        prepared = rank_metrics(reader, context.model_copy(update={"budget": prepare_budget}), prepare=True)
        metric_preparation = {"status": prepared.status, "elapsed_seconds": monotonic()-metric_started}
    ledger = EvidenceLedger()
    mode = profile["knowledge_mode"]
    runbooks, initial = None, None
    if mode != "off":
        options = {"max_hits": budget.retrieval_top_k}
        if mode == "hybrid":
            runbooks = HybridRunbookSearch(knowledge_root, PgVectorIndex(os.getenv("SRE_VECTOR_DATABASE_URL")), **options)
        else:
            runbooks = RunbookSearch(knowledge_root, **options)
        initial = ToolAction(name="search_runbooks", arguments={"query": context.request.alert[:2000],
                                                               "service": alert_service})
    coverage = profile["strategy"] == "B2-coverage"
    dependencies = coverage or profile["strategy"] == "B2-dependency"
    followup = dependencies or profile["strategy"] == "B2-followup"
    ranked = followup or profile["strategy"] == "B2-ranked"
    if ranked:
        initial = ToolAction(name="rank_metrics", arguments={})
    version = profile.get('runtime_version',
                          'trace-pairs-v2' if profile.get('trace_pairs_v2') else 'legacy-v1')
    runtime = build_runtime(context, reader, ledger, RuntimeConfig(
        version=version, source_version=reader.source, prompt_version=context.software_version,
        strategy=profile['strategy'], budget=context.budget,
        evidence_review=bool(profile.get('evidence_review')),
        guide_mode=profile.get('guide_mode', 'off'), schedule=profile.get('schedule')),
        runbooks=runbooks, initial_check=initial)
    tools, publisher = runtime.tools, runtime.publisher
    outcome = InvestigationRunner(context, tools, model, publisher,
        **runtime.runner_kwargs(context, ledger)).run(runtime.strategy, started_at=started)
    usage = [attempt.usage for attempt in outcome.model_attempts if attempt.usage is not None]
    missing_usage = len(outcome.model_attempts) - len(usage)
    attempted_services = {
        event.next_check.arguments["service"] for event in outcome.events
        if event.next_check and event.result and event.result.status != "rejected"
        and event.next_check.arguments.get("service") in context.allowed_services
    }
    ranking = {}
    if ranked:
        ranking["candidate_ranks"] = [
            f"{record.entity}_{canonical_signal(record.content['signal'])}"
            for event in outcome.events if event.next_check and event.next_check.name == "rank_metrics" and event.result
            for record in event.result.records
        ]
        if followup:
            details = [f"{r.entity}_{canonical_signal(r.content['signal'])}" for event in outcome.events
                       if event.next_check and event.next_check.name == "inspect_metric_changes" and event.result
                       for r in event.result.records if r.content["change_status"] in {"changed", "rose_from_zero"}]
            ranks = ranking["candidate_ranks"]
            ranking["initial_ranks"] = ranks.copy()
            ranking["candidate_ranks"] = list(dict.fromkeys([*ranks[:1], *details, *ranks[1:]]))
    events = jsonable_encoder(outcome.events)
    if version == "business-investigation-v1":
        event_encoder = WorkflowEventEncoder()
        events = [event_encoder.encode(event) for event in events]
    return jsonable_encoder({
        **ranking,
        **({'validator_version': runtime.rule_version} if version != 'legacy-v1' else {}),
        **({"trace_preparation": preparation} if preparation else {}),
        **({"metric_preparation": metric_preparation} if metric_preparation else {}),
        "status": outcome.status, "stop_reason": outcome.stop_reason, "report": outcome.final_report,
        "raw_candidate": outcome.raw_candidate, "validation": publisher.last_validation, "events": events,
        "model_attempts": outcome.model_attempts, "actual_model_attempts": len(outcome.model_attempts),
        "inspected_services": sorted(attempted_services), "tool_attempts": tools.attempts,
        "input_tokens": sum(item.input_tokens for item in usage), "output_tokens": sum(item.output_tokens for item in usage),
        "unknown_usage_attempts": missing_usage,
        **({"evidence": ledger.all_evidence(context),
            "query_receipts": ledger.all_receipts(context)}
           if version == "business-investigation-v1" else {}),
    })


def _write_results(directory, slots, records, methods):
    for method in methods:
        target = directory / f"{method}.jsonl"
        staged = target.with_suffix(".jsonl.part")
        with staged.open("w", encoding="utf-8", newline="\n") as stream:
            for slot, (case_id, selected, repeat) in slots.items():
                if selected == method and slot in records:
                    row = records[slot] | {"case_id": case_id, "method": method, "repeat": repeat}
                    stream.write(json.dumps(row, allow_nan=False) + "\n")
        staged.replace(target)


def run_batch(manifest, reader, directory, model, *, boundary, knowledge_root=Path("/app/knowledge")):
    if (boundary["observations"] != manifest["observation_files"]
            or boundary["knowledge"] != manifest["reviewed_knowledge_files"]):
        raise ValueError("audited data differ from the frozen inputs")
    cases = manifest["cases"]
    ablation = "methods" in manifest
    profiles = ABLATION_PROFILES if ablation else M1_PROFILES
    repeats = 3 if ablation else 1
    if manifest.get("version") == "b2-evidence-followup-v1":
        if not ablation or len(cases) != 1:
            raise ValueError("invalid evidence follow-up case selection")
        profiles = {name: M1_PROFILES["B2"] | {"strategy": name} for name in ("B2-ranked", "B2-followup")}
        repeats = 1
    elif manifest.get("version") in {"b2-localization-pilot-v1", "b2-localization-pilot-v2",
                                   "b2-localization-holdout-v1"}:
        holdout = manifest["version"] == "b2-localization-holdout-v1"
        if not ablation or (holdout and (len(cases) != 5 or "public-test-002" in cases)) or (
            not holdout and cases != ["public-test-002"]
        ):
            raise ValueError("invalid localization case selection")
        profiles = {"B2": M1_PROFILES["B2"], "B2-ranked": M1_PROFILES["B2"] | {"strategy": "B2-ranked"}}
        repeats = 3 if holdout else 1
    slots = {
        (f"{case_id}:{method}:{repeat}" if ablation else f"{case_id}:{method}"): (case_id, method, repeat)
        for case_id in cases for method in profiles for repeat in range(1, repeats + 1)
    }
    expected = (set(cases) <= set(reader.cases)) if ablation else (set(cases) == set(reader.cases))
    if (not reader.public_multimodal or not expected or not cases or len(set(cases)) != len(cases)
            or list(slots) != manifest["slots"]
            or (ablation and (manifest["repeats"] != repeats or manifest["methods"] != profiles))):
        raise ValueError("invalid frozen case or method selection")
    if (manifest["prompt_version"] != PROMPT_VERSION or manifest["provider"] != "deepseek"
            or (not ablation and manifest["knowledge_mode"] != "off") or manifest["cost_basis"]["currency"] != "USD"):
        raise ValueError("unsupported frozen runtime configuration")
    budget = BudgetConfig.model_validate(manifest["budget"])
    alert_service = manifest["alert_service"]
    if any(alert_service not in case["allowed_services"] or 2 + 2 * len(case["allowed_services"]) > budget.tool_attempts
           for case in reader.cases.values()):
        raise ValueError("frozen scope or budget cannot accommodate the fixed public protocol")
    basis = manifest["cost_basis"]
    price = Price(basis["input_per_million"], basis["output_per_million"])
    reserve = price.upper_bound(budget.input_tokens, budget.output_tokens, budget.generation_requests)
    stopped = None
    with BatchLedger(directory / "batch.sqlite", manifest) as ledger:
        for slot, (case_id, method, _) in slots.items():
            try:
                if not ledger.reserve(slot, reserve):
                    continue
            except BudgetExceeded as error:
                stopped = str(error)
                break
            started = monotonic()
            try:
                row = _run_case(manifest, reader, model, budget, case_id, slot, profiles[method], knowledge_root)
                cost = (None if row["unknown_usage_attempts"]
                        else price.upper_bound(row["input_tokens"], row["output_tokens"]))
            except Exception as error:
                row = {"status": "failed", "failure": type(error).__name__}
                cost = None
            row.update(elapsed_seconds=monotonic() - started, cost_usd=None,
                       estimated_cost_upper_usd=float(cost) if cost is not None else None)
            ledger.finish(slot, row, cost=cost)
        records = ledger.records()
        _write_results(directory, slots, records, profiles)
        return {"finished": len(records), "expected": len(slots),
                "failed": sum(row["status"] == "failed" for row in records.values()), "stopped": stopped,
                "reserved_or_estimated_usd": str(ledger.reserved_or_known_cost())}


def main():
    parser = argparse.ArgumentParser(description="Execute the frozen public batch inside the isolated runner.")
    parser.add_argument("--manifest", type=Path, default=Path("/app/public-run.json"))
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required for model calls")
    boundary = check_boundary("runner")
    manifest = read_frozen_manifest(args.manifest, args.manifest_sha256)
    config = DeepSeekConfig.from_env()
    if config.model != manifest["model"]:
        parser.error("the model must match the frozen manifest")
    result = run_batch(manifest, SnapshotReader(ROOT / "observations"), ROOT / "results", DeepSeekModel(config),
                       boundary=boundary)
    print(json.dumps(result))
    return int(result["finished"] != result["expected"] or result["failed"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
