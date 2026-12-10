"""Business profile is explicit and reaches worker and evaluation consistently."""

from test_runtime_profile import external_runtime
import json

import pytest

from sre_agent.agent.runtime import RuntimeConfig, build_runtime
from sre_agent.domain.models import BudgetConfig, Candidate
from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
from sre_agent.evaluation.public_batch import _run_case
from sre_agent.settings import RunSettings
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.snapshots import SnapshotReader
from sre_agent import worker


class CandidateModel:
    def __init__(self):
        self.calls = 0
        self.messages = []

    def generate(self, messages, schemas, remaining_tokens):
        self.calls += 1
        self.messages.append(messages)
        return GenerationResponse(output=Candidate(root_cause_entity="edge", granularity="entity",
            status="insufficient_evidence", gaps=("source unproven",)),
            usage=TokenUsage(input_tokens=100, output_tokens=20))


def test_business_bundle_enables_protection_report_and_pinned_guides_only_when_selected(tmp_path,
                                                                                       monkeypatch):
    context, reader = external_runtime(tmp_path)
    monkeypatch.chdir(tmp_path)
    config = RuntimeConfig(version="business-investigation-v1", source_version=reader.source,
        prompt_version=context.software_version, strategy="B2-coverage", budget=context.budget,
        guide_mode="reviewed")
    bundle = build_runtime(context, reader, EvidenceLedger(), config)
    assert bundle.capabilities is not None
    assert bundle.guide_catalog is not None
    assert bundle.publisher.workflow
    assert bundle.protected_context
    assert bundle.estimator_version == "utf8-envelope-upper-bound-v1"
    assert bundle.strategy.initial_check is None
    assert bundle.policy.version == bundle.publisher.policy_version
    old = build_runtime(context, reader, EvidenceLedger(), config.model_copy(update={
        "version": "evidence-loop-v1", "guide_mode": "off"}))
    assert old.guide_catalog is None and not old.protected_context
    with pytest.raises(ValueError, match="policy"):
        build_runtime(context, reader, EvidenceLedger(), config.model_copy(update={
            "review_policy_version": "business-policy-v1",
            "publish_policy_version": "other"}))


def test_worker_and_evaluation_use_same_business_runtime_and_report(tmp_path, monkeypatch):
    context, _ = external_runtime(tmp_path)
    budget = BudgetConfig(input_tokens=24_000)
    eval_model, worker_model = CandidateModel(), CandidateModel()
    evaluated = _run_case({"alert_service": "edge", "alert": "errors",
        "prompt_version": "ops-lite-v2"}, SnapshotReader(tmp_path), eval_model, budget,
        "c", "eval-business", {"strategy": "B2-coverage", "knowledge_mode": "off",
            "knowledge_version": None, "runtime_version": "business-investigation-v1",
            "guide_mode": "off"}, None)
    settings = RunSettings(dataset_snapshot_id="c", allowed_services=("edge", "middle", "storage"),
        software_version="ops-lite-v2", strategy="B2-coverage",
        runtime_version="business-investigation-v1", evidence_event_version=2,
        guide_mode="off", budget=budget)
    row = {"run_id": "worker-business", "execution_id": "owner",
        "request": {"alert": "errors", "alert_service": "edge",
            "window_start": context.request.window_start.isoformat(),
            "window_end": context.request.window_end.isoformat()},
        "config": settings.model_dump(mode="json")}

    class Store:
        def __init__(self):
            self.events = []
            self.finished = None

        def append(self, run_id, execution_id, event, evidence=()):
            self.events.append(event)
            return True

        def finish(self, run_id, execution_id, **kwargs):
            self.finished = kwargs

    store = Store()
    monkeypatch.setattr(worker, "observations_root", lambda: tmp_path)
    monkeypatch.setattr(worker, "model_for", lambda settings, ctx: worker_model)
    worker.execute_run(store, row)
    eval_checks = [event["next_check"]["name"] for event in evaluated["events"]
                   if event["kind"] == "check"]
    worker_checks = [event["next_check"]["name"] for event in store.events
                     if event["kind"] == "check"]
    assert eval_checks == worker_checks
    assert evaluated["stop_reason"] == store.finished["stop_reason"]
    assert evaluated["report"]["workflow_schema_version"] == "business-report-v1"
    assert evaluated["report"]["status"] == store.finished["report"]["status"]
    assert eval_model.calls == worker_model.calls
    assert any(event["kind"] == "route" for event in evaluated["events"])
    assert evaluated["evidence"] and all(item["content_digest"]
        for item in evaluated["evidence"])
    assert evaluated["query_receipts"] and all(item["receipt_id"]
        for item in evaluated["query_receipts"])
    assert any(event["kind"] == "model_input" and event.get("context_manifest")
               for event in store.events)
    assert any(event["kind"] == "model_input" and event["context_manifest"]["delivered"]
               for event in store.events)
    assert any(event["kind"] == "model_input" and event["context_manifest"]["required"]
               for event in store.events)


def test_business_settings_are_explicit_and_old_defaults_stay(tmp_path):
    old = RunSettings(dataset_snapshot_id="c", allowed_services=("edge",))
    assert old.runtime_version == "legacy-v1" and old.guide_mode == "off"
    with pytest.raises(ValueError, match="business"):
        RunSettings(dataset_snapshot_id="c", allowed_services=("edge",),
            runtime_version="business-investigation-v1", strategy="B2-coverage",
            evidence_event_version=1)


def test_reviewed_guide_reaches_model_as_bounded_advisory_data(tmp_path):
    external_runtime(tmp_path)
    model = CandidateModel()
    row = _run_case({"alert_service": "edge", "alert": "errors",
        "prompt_version": "ops-lite-v2"}, SnapshotReader(tmp_path), model,
        BudgetConfig(input_tokens=24_000), "c", "guide-business",
        {"strategy": "B2-coverage", "knowledge_mode": "off", "knowledge_version": None,
         "runtime_version": "business-investigation-v1", "guide_mode": "reviewed"}, None)
    payload = json.loads(model.messages[0][1]["content"])
    assert payload["guides"][0]["guide_id"] == "dependency-propagation"
    assert payload["guides"][0]["steps"]
    assert any(event["kind"] == "model_input" and event["context_manifest"]["guides_included"]
               for event in row["events"])


def test_model_check_is_routed_through_declared_alert_scope(tmp_path):
    context, _ = external_runtime(tmp_path)

    class CheckThenCandidate(CandidateModel):
        def generate(self, messages, schemas, remaining_tokens):
            self.calls += 1
            self.messages.append(messages)
            if self.calls == 1:
                output = ToolAction(name="query_traces", arguments={
                    "service": context.request.alert_service,
                    "window_start": context.request.window_start.isoformat(),
                    "window_end": context.request.window_end.isoformat()})
            else:
                output = Candidate(root_cause_entity="edge", granularity="entity",
                                   status="insufficient_evidence", gaps=("unresolved",))
            return GenerationResponse(output=output,
                usage=TokenUsage(input_tokens=100, output_tokens=20))

    row = _run_case({"alert_service": "edge", "alert": "errors",
        "prompt_version": "ops-lite-v2"}, SnapshotReader(tmp_path), CheckThenCandidate(),
        BudgetConfig(input_tokens=24_000), "c", "routed-model-check",
        {"strategy": "B2-coverage", "knowledge_mode": "off", "knowledge_version": None,
         "runtime_version": "business-investigation-v1", "guide_mode": "off"}, None)
    assert any(event["kind"] == "route" and event["next_check"]["name"] == "query_traces"
               and event["review"]["reason"] == "coverage_unknown"
               for event in row["events"])


def test_low_shared_tool_budget_is_reported_without_extra_probe(tmp_path):
    external_runtime(tmp_path)
    row = _run_case({"alert_service": "edge", "alert": "errors",
        "prompt_version": "ops-lite-v2"}, SnapshotReader(tmp_path), CandidateModel(),
        BudgetConfig(input_tokens=24_000, tool_attempts=1), "c", "low-business",
        {"strategy": "B2-coverage", "knowledge_mode": "off", "knowledge_version": None,
         "runtime_version": "business-investigation-v1", "guide_mode": "off"}, None)
    assert row["tool_attempts"] == 1
    assert row["stop_reason"] == "tool_attempt_limit"
    assert any(item["kind"] == "budget" for item in row["report"]["investigation_limits"])
