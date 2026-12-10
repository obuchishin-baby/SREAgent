import json
import asyncio
from collections import Counter

import pytest

from test_evidence_followup import trace_case
from test_metric_semantics import metric_context

from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.snapshots import SnapshotReader


def external_runtime(tmp_path):
    trace_case(tmp_path, 90)
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["source"] = "ops-lite-telemetry-v1"
    path.write_text(json.dumps(manifest))
    reader = SnapshotReader(tmp_path)
    assert reader.prepare_traces("c")["status"] == "ok"
    context = metric_context(reader).model_copy(update={"software_version": "ops-lite-v2"})
    return context, reader


def test_explicit_runtime_profile_builds_bounded_tools_review_and_rule(tmp_path):
    from sre_agent.agent.runtime import RuntimeConfig, build_runtime

    context, reader = external_runtime(tmp_path)
    config = RuntimeConfig(version="evidence-loop-v1", source_version=reader.source,
        prompt_version=context.software_version, strategy="B2-coverage", budget=context.budget)
    bundle = build_runtime(context, reader, EvidenceLedger(), config)
    assert "query_trace_pairs" in {schema["function"]["name"] for schema in bundle.tools.schemas()}
    assert bundle.reviewer is not None and bundle.rule_version == "external-error-path-v3"
    assert bundle.record_model_inputs
    assert bundle.strategy.coverage


def test_legacy_runtime_keeps_old_b1_b2_capabilities_and_rejects_mismatched_scope(tmp_path):
    from sre_agent.agent.runtime import RuntimeConfig, build_runtime

    context, reader = external_runtime(tmp_path)
    for strategy in ("B1", "B2"):
        config = RuntimeConfig(source_version=reader.source, prompt_version=context.software_version,
                               strategy=strategy, budget=context.budget)
        bundle = build_runtime(context, reader, EvidenceLedger(), config)
        assert "query_trace_pairs" not in {schema["function"]["name"]
                                            for schema in bundle.tools.schemas()}
        assert bundle.rule_version == "public-latency-v1"
    with pytest.raises(ValueError, match="source"):
        build_runtime(context, reader, EvidenceLedger(), config.model_copy(
            update={"source_version": "forged"}))
    with pytest.raises(ValueError, match="budget"):
        build_runtime(context, reader, EvidenceLedger(), config.model_copy(
            update={"budget": context.budget.model_copy(update={"tool_attempts": 999})}))


def test_evaluation_and_worker_share_explicit_runtime_capabilities(tmp_path, monkeypatch):
    from sre_agent.evaluation.public_batch import _run_case
    from sre_agent.settings import RunSettings
    from sre_agent import worker
    from sre_agent.domain.models import BudgetConfig
    from sre_agent.domain.ports import GenerationResponse, TokenUsage
    from sre_agent.domain.models import Candidate

    context, _ = external_runtime(tmp_path)
    budget = BudgetConfig(input_tokens=24_000)

    class ProbeModel:
        def __init__(self):
            self.menus = []

        def generate(self, messages, schemas, max_tokens):
            self.menus.append({item["function"]["name"] for item in schemas})
            return GenerationResponse(output=Candidate(root_cause_entity="middle",
                granularity="entity", status="insufficient_evidence",
                gaps=["linked evidence remains incomplete"]),
                usage=TokenUsage(input_tokens=100, output_tokens=20))

    eval_model, worker_model = ProbeModel(), ProbeModel()
    evaluated = _run_case({"alert_service": "edge", "alert": "errors", "prompt_version": "ops-lite-v2"},
        SnapshotReader(tmp_path), eval_model, budget, "c", "eval-slot",
        {"strategy": "B2-coverage", "knowledge_mode": "off", "knowledge_version": None,
         "runtime_version": "evidence-loop-v1"}, None)
    settings = RunSettings(dataset_snapshot_id="c", allowed_services=("edge", "middle", "storage"),
        software_version="ops-lite-v2", strategy="B2-coverage", runtime_version="evidence-loop-v1",
        evidence_event_version=2, budget=budget)
    row = {"run_id": "worker-slot", "execution_id": "run-1",
           "request": {"alert": "errors", "alert_service": "edge",
                       "window_start": context.request.window_start.isoformat(),
                       "window_end": context.request.window_end.isoformat()},
           "config": settings.model_dump(mode="json")}

    class Store:
        events = []
        evidence = []
        finished = None

        def append(self, run_id, execution_id, event, evidence=()):
            self.events.append(event)
            self.evidence.extend(evidence)
            return True

        def finish(self, run_id, execution_id, **kwargs):
            self.finished = kwargs

    store = Store()
    monkeypatch.setattr(worker, "observations_root", lambda: tmp_path)
    monkeypatch.setattr(worker, "model_for", lambda settings, ctx: worker_model)
    worker.execute_run(store, row)
    assert eval_model.menus == worker_model.menus
    assert any("query_trace_pairs" in menu for menu in eval_model.menus)
    assert evaluated["stop_reason"] == store.finished["stop_reason"]
    assert evaluated["report"]["status"] == store.finished["report"]["status"]
    eval_reviews = [event["review"] for event in evaluated["events"]
                    if event["kind"] == "evidence_review"]
    worker_reviews = [event["review"] for event in store.events
                      if event["kind"] == "evidence_review"]
    assert eval_reviews and worker_reviews
    assert [item["status"] for item in eval_reviews] == [item["status"] for item in worker_reviews]
    assert [item["conditions"] for item in eval_reviews] == [item["conditions"] for item in worker_reviews]
    def role_counts(reviews):
        return [Counter((entry["claim"], entry["role"]) for entry in item["evidence_roles"])
                for item in reviews]
    assert role_counts(eval_reviews) == role_counts(worker_reviews)
    from sre_agent.domain.models import RunContext, RunInput
    worker_context = RunContext(run_id="worker-slot", request=RunInput.model_validate(row["request"]),
        dataset_snapshot_id="c", allowed_services=settings.allowed_services,
        software_version=settings.software_version, budget=budget)
    replayed = EvidenceLedger.restore(worker_context, store.evidence, store.events)
    assert replayed.all_receipts(worker_context)
    assert any(receipt.tool_name == "inspect_trace_changes"
               for receipt in replayed.all_receipts(worker_context))


def test_new_worker_capability_requires_versioned_receipts_and_coverage_strategy():
    from sre_agent.settings import RunSettings

    base = {"dataset_snapshot_id": "c", "allowed_services": ("edge", "middle"),
            "software_version": "ops-lite-v2", "runtime_version": "evidence-loop-v1"}
    with pytest.raises(ValueError):
        RunSettings(**base, strategy="B2", evidence_event_version=2)
    with pytest.raises(ValueError):
        RunSettings(**base, strategy="B2-coverage", evidence_event_version=1)


def test_api_replays_new_and_legacy_events_read_only_and_config_rolls_back():
    from sre_agent.api.app import create_app
    from sre_agent.settings import RunSettings
    from sre_agent.agent.runtime import RuntimeConfig

    receipts = [{"receipt_id": "receipt-1", "schema_version": 2}]
    events = [{"seq": 1, "event": {"kind": "check", "query_receipts": receipts}},
              {"seq": 2, "event": {"kind": "check"}}]

    class Store:
        reads = 0

        def get(self, run_id):
            self.reads += 1
            return {"run_id": run_id, "status": "completed", "config": {"runtime_version": "legacy-v1"}}

        def events(self, run_id, after=0, limit=50):
            self.reads += 1
            return [item for item in events if item["seq"] > after][:limit]

        def evidence(self, run_id):
            self.reads += 1
            return [{"evidence_id": "ev-1"}]

    def get(app, path):
        messages = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        asyncio.run(app({"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "scheme": "http", "method": "GET", "path": path,
            "root_path": "", "headers": [], "query_string": b"", "server": ("localhost", 8000),
            "client": ("127.0.0.1", 4000)}, receive, send))
        return messages[0]["status"], json.loads(b"".join(
            message.get("body", b"") for message in messages[1:]))

    store = Store()
    app = create_app(store=store)
    status, trace = get(app, "/investigations/run-1/trace")
    assert status == 200 and trace["events"] == events
    assert get(app, "/investigations/run-1/evidence")[1]["evidence"] == [{"evidence_id": "ev-1"}]
    assert store.reads == 4 and events[0]["event"]["query_receipts"] == receipts

    rolled_back = RunSettings(dataset_snapshot_id="c", allowed_services=("edge",),
                              runtime_version="legacy-v1")
    assert RuntimeConfig(source_version="ops-lite-telemetry-v1", prompt_version="ops-lite-v2",
        strategy="B2", budget=rolled_back.budget).version == "legacy-v1"
