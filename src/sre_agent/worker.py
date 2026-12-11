import argparse
import logging
import os
from pathlib import Path
from time import sleep

from fastapi.encoders import jsonable_encoder

from sre_agent.agent.model import PROMPT_VERSION, DeepSeekConfig, DeepSeekModel
from sre_agent.agent.runner import InvestigationRunner
from sre_agent.agent.runtime import RuntimeConfig, build_runtime
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.agent.strategies import FixedStrategy
from sre_agent.domain.models import Candidate, RunContext, RunInput, RunStatus
from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
from sre_agent.settings import RunSettings, database_url, observations_root
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.runbooks import RunbookSearch
from sre_agent.tools.snapshots import SnapshotReader


LOGGER = logging.getLogger(__name__)


class LeaseLost(RuntimeError):
    pass


def check_event_payload(event, context, ledger, seen_receipts: set[str]) -> tuple[dict, set[str]]:
    payload = jsonable_encoder(event)
    if event.kind != "check" or event.result is None:
        return payload, set()
    new = {}
    for ref in event.result.evidence_ids:
        for receipt in ledger.receipts_for(context, ref):
            if receipt.receipt_id not in seen_receipts:
                new[receipt.receipt_id] = receipt
    if not event.result.evidence_ids:
        for receipt in ledger.all_receipts(context):
            if (not receipt.evidence_ids and receipt.source == event.result.source
                    and receipt.status == event.result.status
                    and receipt.query_window == event.result.query_window
                    and receipt.receipt_id not in seen_receipts):
                new[receipt.receipt_id] = receipt
    if new:
        payload["event_schema_version"] = 2
        payload["query_receipts"] = [receipt.model_dump(mode="json") for receipt in new.values()]
    return payload, set(new)


def worker_event_payload(event, context, ledger, seen_receipts: set[str], settings) -> tuple[dict, set[str]]:
    if settings.evidence_event_version == 2:
        payload, ids = check_event_payload(event, context, ledger, seen_receipts)
        if event.kind == "model_input" and event.input_payload is not None:
            payload["event_schema_version"] = 3
        return payload, ids
    return jsonable_encoder(event), set()


def model_for(settings, context):
    if settings.model_mode == "deepseek":
        if settings.prompt_version != PROMPT_VERSION:
            raise ValueError("worker prompt does not match the frozen configuration")
        config = DeepSeekConfig.from_env()
        if config.model != settings.model:
            raise ValueError("worker model does not match the frozen configuration")
        from dataclasses import replace
        return DeepSeekModel(replace(config, propagation=settings.runtime_version == "business-investigation-v1"
                                    and context.software_version.startswith("ops-lite-")))
    checks = FixedStrategy(settings.fixed_target_service).checks(context) if settings.strategy == "B2" else ()
    candidate = Candidate(
        root_cause_entity=settings.fixed_target_service, granularity="entity",
        status="insufficient_evidence", gaps=["scripted demo does not assert a root cause"],
    )
    return ScriptedModel([
        GenerationResponse(output=output, usage=TokenUsage(input_tokens=10, output_tokens=5))
        for output in (*checks, candidate, candidate)
    ])


def execute_run(store, row):
    settings = RunSettings.model_validate(row["config"])
    context = RunContext(
        run_id=str(row["run_id"]), request=RunInput.model_validate(row["request"]),
        dataset_snapshot_id=settings.dataset_snapshot_id, allowed_services=settings.allowed_services,
        software_version=settings.software_version, knowledge_version=settings.knowledge_version,
        budget=settings.budget,
    )
    ledger = EvidenceLedger()
    runbooks = None
    if settings.knowledge_mode != "off":
        root = Path(os.getenv("SRE_KNOWLEDGE_ROOT") or "knowledge")
        options = {"max_hits": context.budget.retrieval_top_k}
        if settings.knowledge_mode == "hybrid":
            from sre_agent.knowledge.hybrid import HybridRunbookSearch
            from sre_agent.knowledge.vector_index import PgVectorIndex

            runbooks = HybridRunbookSearch(root, PgVectorIndex(os.getenv("SRE_VECTOR_DATABASE_URL")), **options)
        else:
            runbooks = RunbookSearch(root, **options)
    reader = SnapshotReader(observations_root())
    if settings.runtime_version in {"evidence-loop-v1", "business-investigation-v1"}:
        reader.prepare_traces(settings.dataset_snapshot_id)
    runtime = build_runtime(context, reader, ledger, RuntimeConfig(
        version=settings.runtime_version, source_version=reader.source,
        prompt_version=context.software_version, strategy=settings.strategy,
        budget=context.budget, fixed_target_service=settings.fixed_target_service,
        evidence_review=settings.evidence_review, guide_mode=settings.guide_mode), runbooks=runbooks,
        initial_check=ToolAction(name="search_runbooks", arguments={
            "query": context.request.alert[:2000], "service": context.request.alert_service,
        }) if runbooks is not None else None)
    tools = runtime.tools
    model = model_for(settings, context)
    publisher = runtime.publisher

    def append(event, evidence=()):
        if not store.append(row["run_id"], row["execution_id"], jsonable_encoder(event), evidence=evidence):
            raise LeaseLost

    seen_receipts: set[str] = set()
    from sre_agent.storage.workflow_events import WorkflowEventEncoder
    event_encoder = WorkflowEventEncoder() if settings.runtime_version == "business-investigation-v1" else None

    def on_event(event):
        evidence = []
        for evidence_id in event.result.evidence_ids if event.result is not None else ():
            record = ledger.read(context, evidence_id)
            if record is not None:
                evidence.append(record.model_dump(mode="json", exclude={"content_digest", "source_sampled"}
                    if settings.evidence_event_version == 1 else set()))
        payload, receipt_ids = worker_event_payload(event, context, ledger, seen_receipts, settings)
        if event_encoder is not None:
            payload = event_encoder.encode(payload)
        append(payload, evidence)
        seen_receipts.update(receipt_ids)

    runner_options = runtime.runner_kwargs(context, ledger)
    runner_options["record_model_inputs"] |= settings.evidence_event_version == 2
    outcome = InvestigationRunner(context, tools, model, publisher, on_event=on_event,
        **runner_options).run(runtime.strategy)
    for attempt in outcome.model_attempts:
        append({"kind": "model_attempt", **jsonable_encoder(attempt)})
    if publisher.last_validation:
        append({"kind": "validation", "checks": jsonable_encoder(publisher.last_validation)})
    report = outcome.final_report
    if report is not None:
        refs = {}
        for event in outcome.events:
            for ref in getattr(event.result, "knowledge_refs", ()):
                refs.setdefault(ref.knowledge_ref, ref)
        if refs:
            report = report.model_copy(update={"knowledge_refs": tuple(refs.values())})
    store.finish(
        row["run_id"], row["execution_id"], status=outcome.status,
        report=report.model_dump(mode="json") if report else None,
        raw_candidate=outcome.raw_candidate.model_dump(mode="json") if outcome.raw_candidate else None,
        stop_reason=outcome.stop_reason,
    )


def process_next(store, *, execute=execute_run) -> bool:
    store.expire()
    row = store.claim()
    if row is None:
        return False
    try:
        execute(store, row)
    except LeaseLost:
        LOGGER.warning("investigation lease was lost")
    except Exception as error:
        LOGGER.error("investigation execution failed: %s", type(error).__name__)
        store.finish(row["run_id"], row["execution_id"], status=RunStatus.FAILED, stop_reason="worker_error")
    return True


def main():
    from sre_agent.storage.runs import RunStore

    parser = argparse.ArgumentParser(description="Execute queued investigations.")
    parser.add_argument("--once", action="store_true")
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    store = RunStore(database_url())
    store.migrate()
    if options.once:
        process_next(store)
        return
    while True:
        if not process_next(store):
            sleep(0.5)


if __name__ == "__main__":
    main()
