"""Reproduce the independent follow-up review findings before fixing them."""

import json
import pytest
from fastapi.encoders import jsonable_encoder

from test_context_scope_recovery import setup as scope_setup
from test_workflow_end_to_end import scenario
from test_workflow_routing import setup

from sre_agent.agent.budget import RunBudget
from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.runner import InvestigationRunner, Phase
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.agent.workflow import ScheduledCheck, propose_next_check
from sre_agent.domain.models import Candidate
from sre_agent.domain.ports import ToolAction
from sre_agent.knowledge.guides import GuideLoadResult


@pytest.mark.parametrize("phase", ["abnormal", "normal", None])
def test_business_policy_requires_explicit_consistent_healthy_and_incident_roles(phase):
    from test_external_validation import external_case
    from sre_agent.agent.policy import build_policy_bundle
    from sre_agent.agent.evidence_analysis import POLICY_VERSION
    from sre_agent.storage.evidence import EvidenceLedger
    scope, _, result, original = external_case()
    ledger = EvidenceLedger()
    results, refs = [], []
    for service in ("front", "app"):
        rows = tuple(row.model_copy(update={"content": {**row.content, "phase": phase}})
                     for row in result.records if row.entity == service)
        selected = result.model_copy(update={"records": rows, "evidence_ids": ()})
        acquired = ledger.add_result(scope, selected)
        results.append(selected.model_copy(update={"evidence_ids": acquired}))
        refs.extend(acquired)
    candidate = original.model_copy(update={"supporting_evidence_ids": tuple(refs),
        "propagation_edges": (original.propagation_edges[0].model_copy(update={"evidence_ids": tuple(refs)}),)})
    policy = build_policy_bundle(POLICY_VERSION)
    report = ReportPublisher(ledger, validator=policy.validator)(scope, (candidate,), tuple(results), "candidate_ready")
    assert report.status == "insufficient_evidence"
    assert any("baseline" in gap.lower() or "phase" in gap.lower()
               for gap in report.findings[0].gaps)
    legacy = build_policy_bundle("business-policy-v1")
    assert ReportPublisher(ledger, validator=legacy.validator)(
        scope, (candidate,), tuple(results), "candidate_ready").status == "supported"


def test_untrusted_candidate_endpoint_is_a_gap_not_an_uncaught_exception():
    from test_external_validation import external_case
    from sre_agent.agent.evidence_analysis import analyze, POLICY_VERSION
    from sre_agent.domain.investigation import ClaimRef
    scope, ledger, _, candidate = external_case()
    candidate = candidate.model_copy(update={"propagation_edges": (
        candidate.propagation_edges[0].model_copy(update={"source": "unauthorized"}),)})
    analysis = analyze(scope, (ClaimRef(claim_id="c", revision=1, candidate=candidate),),
                       ledger, policy_version=POLICY_VERSION)
    assert any("scope" in gap.detail or "unauthorized" in gap.detail for gap in analysis.gaps)


def test_deepseek_native_indicator_uses_actual_protected_metric_fields():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel
    from sre_agent.agent.context import build_protected_context
    from sre_agent.agent.evidence_analysis import analyze, POLICY_VERSION
    from sre_agent.domain.investigation import ClaimRef, InvestigationState, ProtectionRequirement
    from sre_agent.domain.models import ToolResult
    from test_external_validation import external_case
    scope, ledger, trace, candidate = external_case()
    row = trace.records[0].model_copy(update={"source_record_id": "metric",
        "content": {"signal": "latency_ms", "value": 100}})
    ref, = ledger.add_result(scope, ToolResult(status="ok", source="snapshot:external-999:metrics",
        records=(row,), query_window=trace.query_window, coverage=trace.coverage))
    record = ledger.read(scope, ref)
    requirement = ProtectionRequirement(evidence_id=ref, required_fields=("entity", "content.signal"),
        receipt_refs=tuple(receipt.receipt_id for receipt in ledger.receipts_for(scope, ref)),
        atomic_group_id="metric", content_digest=record.content_digest)
    state = InvestigationState(scope=scope, activity="triage", budget_ref="b")
    analysis = analyze(scope, (), ledger, policy_version=POLICY_VERSION)
    package = build_protected_context(state, analysis, ledger, (requirement,), schemas=[], limit=50_000)
    captured = []
    def transport(request, timeout):
        captured.append(json.loads(request.data))
        return {"usage": {"prompt_tokens": 100, "completion_tokens": 10}, "choices": [{"message": {
            "tool_calls": [{"type": "function", "function": {"name": "submit_candidate",
                "arguments": json.dumps({"root_cause_entity": "front", "indicator": "latency_ms",
                                         "status": "insufficient_evidence"})}}]}}]}
    response = DeepSeekModel(DeepSeekConfig("test", "fake"), transport=transport).generate(package.messages, [], 500)
    assert response.output.indicator == "latency_ms"
    assert "latency_ms" in str(captured[0]["tools"])


@pytest.mark.parametrize("runtime_version,propagation", [("business-investigation-v1", True), ("legacy-v1", False)])
def test_worker_external_model_has_same_propagation_schema_as_smoke(monkeypatch, runtime_version, propagation):
    from sre_agent import worker
    from sre_agent.settings import RunSettings
    from test_external_validation import external_case
    scope, _, _, _ = external_case()
    for key, value in {"SRE_MODEL_API_KEY": "fake", "SRE_MODEL": "test", "SRE_MODEL_PROVIDER": "deepseek"}.items():
        monkeypatch.setenv(key, value)
    settings = RunSettings(dataset_snapshot_id=scope.dataset_snapshot_id,
        allowed_services=tuple(scope.allowed_services), model_mode="deepseek", model="test",
        runtime_version=runtime_version, evidence_event_version=2, software_version="ops-lite-v2",
        strategy="B2-coverage")
    model = worker.model_for(settings, scope)
    _, schemas = model.wire_input([{"role": "user", "content": json.dumps({
        "allowed_services": list(scope.allowed_services)})}], [])
    assert ("propagation_edges" in schemas[0]["function"]["parameters"]["properties"]) is propagation


def test_missing_request_and_usage_cannot_pass_contract_budget_audit():
    from test_workflow_acceptance import run
    from sre_agent.evaluation.workflow_acceptance import score_contracts
    artifact = run(({"kind": "model_failure", "request_id": "r1", "stop_reason": "timeout"},),
                   model_attempts=1)
    report = score_contracts((artifact,))
    assert not report.runs[0].passed
    assert report.unrecorded_inputs == 1
    assert "usage_not_recorded" in report.runs[0].reasons


def test_provider_per_request_limits_are_checked_even_when_total_is_small():
    from test_workflow_acceptance import run, protected_input
    from sre_agent.evaluation.workflow_acceptance import score_contracts
    from sre_agent.domain.models import BudgetConfig
    artifact = run((protected_input(), {"kind": "model_usage", "request_id": "req1",
        "provider_usage": {"input_tokens": 101, "output_tokens": 1}}),
        budget=BudgetConfig(input_tokens=100, output_tokens=10, total_tokens=1000).model_dump(mode="json"),
        model_attempts=1, input_tokens=101, output_tokens=1)
    assert score_contracts((artifact,)).over_budget_executions > 0


def test_failure_before_reread_cannot_explain_later_silent_loss():
    from test_workflow_acceptance import run
    from sre_agent.evaluation.workflow_acceptance import score_contracts
    artifact = run(({"kind": "model_failure", "request_id": "old", "stop_reason": "timeout"},
        {"kind": "check", "next_check": {"name": "read_evidence", "arguments": {"evidence_id": "ev1"}},
         "result": {"status": "ok", "evidence_ids": ["ev1"]}}), tool_attempts=1)
    report = score_contracts((artifact,))
    assert report.silent_losses == 1
    assert report.unsent_reasons == {}


def test_candidate_append_delta_requires_its_previous_history():
    from sre_agent.storage.workflow_events import WorkflowEventEncoder, expand_workflow_events
    encoder = WorkflowEventEncoder()
    encoder.encode({"kind": "hypothesis", "hypotheses": [{"root_cause_entity": "A"}]})
    second = encoder.encode({"kind": "hypothesis", "hypotheses": [
        {"root_cause_entity": "A"}, {"root_cause_entity": "B"}]})
    with pytest.raises(ValueError, match="base|history"):
        expand_workflow_events([second])


def test_smoke_reserves_output_before_model_creation_and_refuses_interrupted_retry(tmp_path):
    from scripts.run_workflow_smoke import run_smoke
    from test_runtime_profile import external_runtime
    observations = tmp_path / "observations"
    observations.mkdir()
    external_runtime(observations)
    def interrupted(config):
        raise RuntimeError("simulated process interruption")
    kwargs = {"live": True, "environment": {"SRE_MODEL_API_KEY": "fake"}, "model_factory": interrupted}
    with pytest.raises(RuntimeError):
        run_smoke(observations, "c", "edge", "ops-lite-v2", tmp_path / "smoke", **kwargs)
    with pytest.raises(FileExistsError):
        run_smoke(observations, "c", "edge", "ops-lite-v2", tmp_path / "smoke", **kwargs)


def test_pending_read_is_present_in_final_state_when_no_next_request_is_allowed(tmp_path):
    from sre_agent.agent.model import ModelAttempt
    from sre_agent.agent.budget import BudgetStop
    from sre_agent.domain.ports import TokenUsage
    from sre_agent.storage.workflow_events import rebuild_workflow_state
    runner, _, _, ledger = scenario(tmp_path)
    runner.budget = RunBudget(runner.context.budget)
    runner.phase = Phase.VERIFY
    runner._collect(ToolAction(name="query_traces", arguments={"service": "front",
        "window_start": runner.context.request.window_start.isoformat(),
        "window_end": runner.context.request.window_end.isoformat()}), "acquire trace")
    ref = ledger.all_evidence(runner.context)[0].evidence_id
    runner._collect(ToolAction(name="read_evidence", arguments={"evidence_id": ref,
        "field_paths": ["content.status_code"]}), "read status")
    for _ in range(runner.context.budget.generation_requests):
        runner.model._attempts.append(ModelAttempt("ok", TokenUsage(input_tokens=1, output_tokens=1), "simulated", None))
    with pytest.raises(BudgetStop):
        runner._generate(allow_tools=False)
    runner._phase(Phase.REPORT)
    assert rebuild_workflow_state(jsonable_encoder(runner.events))["pending_deliveries"]


def test_partial_single_service_trace_does_not_complete_guide_comparison(tmp_path):
    state, _, guides, caps, tools, ledger = setup(tmp_path)
    guide = guides.load("dependency-propagation", "v1")
    state = state.model_copy(update={"activity": "specialist",
        "guide_progress": {guide.guide_id: "compare"}})
    runner = InvestigationRunner(state.scope, tools, ScriptedModel([]), ReportPublisher(ledger),
        workflow_state=state, capabilities=caps, evidence_ledger=ledger, guide_catalog=guides)
    runner.budget = RunBudget(state.scope.budget)
    runner.results.extend((GuideLoadResult(status="ok", guide=guide),
                           GuideLoadResult(status="ok", guide=guide)))
    midpoint = state.scope.request.window_start + (
        state.scope.request.window_end - state.scope.request.window_start) / 2
    runner._collect(ToolAction(name="query_traces", arguments={"service": "edge",
        "window_start": midpoint.isoformat(), "window_end": state.scope.request.window_end.isoformat()}),
        "inspect a single-service incident window")
    assert runner.workflow_state.guide_progress[guide.guide_id] == "compare"
    assert not any(event.kind == "guide_step_advanced" for event in runner.events)


def test_comparison_step_does_not_reuse_unqualified_scope_query(tmp_path):
    state, analysis, guides, caps, _, _ = setup(tmp_path)
    state = state.model_copy(update={"activity": "specialist",
        "guide_progress": {"dependency-propagation": "compare"}})
    decision = propose_next_check(state, analysis, guides, caps, None)
    assert not (isinstance(decision, ScheduledCheck) and decision.step_id == "compare"
                and decision.action.name == "query_traces")


def test_same_claim_revision_keeps_stable_id_and_does_not_create_false_deferrals(tmp_path):
    runner, _, _, _ = scenario(tmp_path)
    runner.phase = Phase.VERIFY
    candidate = Candidate(root_cause_entity="front", granularity="entity", status="insufficient_evidence")
    runner._remember(candidate)
    initial = runner.workflow_state.active_claims[0]
    for index in range(4):
        runner._remember(candidate.model_copy(update={"gaps": (f"revision {index}",)}))
    assert len(runner.workflow_state.active_claims) == 1
    current = runner.workflow_state.active_claims[0]
    assert current.claim_id == initial.claim_id
    assert current.revision == initial.revision + 4
    assert not runner.workflow_state.deferred_claims
    assert len(runner.candidates) == 5


def test_revising_narrowed_claim_preserves_only_the_truly_deferred_claim():
    runner, _, _, claims, _ = scope_setup()
    runner._generate(allow_tools=False)
    runner._remember(claims[-1].candidate)
    assert runner.workflow_state.deferred_claims == claims[:-1]
    assert len(runner.workflow_state.active_claims) == 1
    assert runner.workflow_state.active_claims[0].claim_id == claims[-1].claim_id


@pytest.mark.parametrize("explicit_normal", [True, False])
def test_bound_comparison_step_checks_all_four_explicit_roles_and_receipts(tmp_path, explicit_normal):
    from sre_agent.agent.evidence_analysis import analyze, POLICY_VERSION
    runner, _, runtime, ledger = scenario(tmp_path)
    reader = runtime.tools._reader
    if not explicit_normal:
        path = reader.root / runner.context.dataset_snapshot_id / "traces.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for row in rows:
            row["content"]["phase"] = "abnormal"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    reader.prepare_traces(runner.context.dataset_snapshot_id)
    runner.budget = RunBudget(runner.context.budget)
    runner.phase = Phase.COLLECT
    runner._collect(ToolAction(name="load_investigation_guide", arguments={
        "guide_id": "dependency-propagation", "version": "v1"}), "load guide")
    runner._collect(ToolAction(name="get_dependencies", arguments={"service": "front"}), "discover link")
    runner.workflow_state = runner.workflow_state.model_copy(update={
        "guide_progress": {"dependency-propagation": "compare"}})
    analysis = analyze(runner.context, (), ledger, policy_version=POLICY_VERSION)
    decision = runner.route_next(analysis, runtime.guide_catalog, None)
    assert decision.action.name == "query_trace_pairs" and decision.step_id == "compare"
    assert runner.workflow_state.guide_progress["dependency-propagation"] == (
        "counter" if explicit_normal else "compare")
    assert any(event.kind == ("guide_step_advanced" if explicit_normal else "guide_step_incomplete")
               and event.purpose == "compare" for event in runner.events)


def test_live_preflight_rejects_frozen_policy_that_differs_from_actual_runtime(tmp_path):
    from scripts.run_workflow_evaluation import assert_arm_runtime
    from test_workflow_evaluation_protocol import anonymous_protocol
    _, _, runtime, _ = scenario(tmp_path)
    arm = anonymous_protocol().arms[0]
    assert arm.policy_version == "business-policy-v1" and runtime.policy.version == "business-policy-v2"
    with pytest.raises(ValueError, match="policy"):
        assert_arm_runtime(arm, runtime)


@pytest.mark.parametrize("unknown_usage", [True, False])
def test_batch_freezes_actual_attempt_before_stopping_for_unknown_usage_or_cost(tmp_path, unknown_usage):
    from scripts.run_workflow_evaluation import execute_protocol
    from test_workflow_evaluation_protocol import anonymous_protocol
    from sre_agent.evaluation.workflow_acceptance import RunArtifact
    protocol = anonymous_protocol()
    called = []
    def run_one(position, group, arm):
        called.append(position)
        return RunArtifact(run_id="failed-attempt", group_id=position.group_id,
            method=position.method, repeat=position.repeat, source="frozen", fingerprint="source",
            allowed_services=("edge",), allowed_tools=(), budget=arm.budget,
            events=({"kind": "model_failure", "request_id": "request-1", "stop_reason": "timeout"},)
                   if unknown_usage else (),
            tool_attempts=0, model_attempts=1 if unknown_usage else 0,
            input_tokens=0, output_tokens=0, stop_reason="timeout" if unknown_usage else "candidate_ready",
            cost_usd=None if unknown_usage else protocol.max_cost_usd + 1)
    status = execute_protocol(protocol, tmp_path / "batch", run_one)
    assert status["status"] == ("stopped_unknown_usage" if unknown_usage else "stopped_cost_cap")
    assert status["observed_positions"] == len(called) == 1
    path = tmp_path / "batch" / protocol.positions[0].location
    assert path.exists()
    frozen = RunArtifact.model_validate_json(path.read_text(encoding="utf-8"))
    if unknown_usage:
        assert frozen.cost_usd is None and frozen.events[0]["stop_reason"] == "timeout"
