"""A blocked protected input narrows claims, never the required evidence group."""

import json

import pytest

from test_external_validation import external_case

from sre_agent.agent.budget import RunBudget
from sre_agent.agent.context import ContextLimit, build_protected_context
from sre_agent.agent.evidence_analysis import POLICY_VERSION, analyze
from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.runner import InvestigationRunner, Phase
from sre_agent.agent.strategies import DynamicStrategy
from sre_agent.domain.investigation import CapabilityCatalog, ClaimRef, ContextPackage, InvestigationState
from sre_agent.domain.ports import GenerationResponse, TokenUsage


class Tools:
    attempts = 0

    def schemas(self):
        return []


class Model:
    def __init__(self, candidate):
        self.candidate = candidate
        self.inputs = []

    def generate(self, messages, schemas, max_tokens):
        self.inputs.append(messages)
        return GenerationResponse(output=self.candidate,
            usage=TokenUsage(input_tokens=100, output_tokens=20))


def setup(*, limit=None, multiple=True):
    scope, ledger, result, candidate = external_case()
    # A real acquired log is mandatory counterevidence for both claims.
    log = result.records[0].model_copy(update={"source_record_id": "counter-log",
        "content": {"message": "连接已归还，错误仍持续", "event": "returned"}})
    counter, = ledger.add_result(scope, result.model_copy(update={
        "source": "snapshot:external-999:logs", "records": (log,), "evidence_ids": ()}))
    candidate = candidate.model_copy(update={"counter_evidence_ids": (counter,)})
    claims = tuple(ClaimRef(claim_id=f"claim-{i}", revision=1, candidate=candidate)
                   for i in range(2 if multiple else 1))
    state = InvestigationState(scope=scope, activity="specialist", active_claims=claims,
                               budget_ref=scope.run_id)
    analysis = analyze(scope, claims[-1:], ledger, policy_version=POLICY_VERSION)
    single = build_protected_context(state.model_copy(update={"active_claims": claims[-1:]}),
        analysis, ledger, analysis.requirements, schemas=[], limit=50_000)
    assert isinstance(single, ContextPackage)
    budget = scope.budget.model_copy(update={
        "input_tokens": limit or single.estimated_usage + 100,
        "total_tokens": 60_000})
    scope = scope.model_copy(update={"budget": budget})
    state = state.model_copy(update={"scope": scope})
    model = Model(candidate)
    runner = InvestigationRunner(scope, Tools(), model, ReportPublisher(ledger, workflow=True),
        workflow_state=state, capabilities=CapabilityCatalog(version="test", capabilities=()),
        protected_context=True, evidence_ledger=ledger, record_model_inputs=True)
    runner.phase = Phase.VERIFY
    runner.budget = RunBudget(budget)
    return runner, model, ledger, claims, counter


def test_multiple_claims_narrow_to_latest_with_complete_group_and_rebuttal():
    runner, model, ledger, claims, counter = setup()
    original_budget = runner.context.budget
    runner._generate(allow_tools=False)
    assert runner.workflow_state.active_claims == claims[-1:]
    assert runner.workflow_state.deferred_claims == claims[:-1]
    assert len(model.inputs) == len(runner.model.attempts) == 1
    payload = json.loads(model.inputs[0][1]["content"])
    assert [claim["claim_id"] for claim in payload["claims"]] == [claims[-1].claim_id]
    assert payload["deferred_claim_ids"] == [claims[0].claim_id]
    assert any(item["fields"].get("content.message") == "连接已归还，错误仍持续"
               for item in payload["evidence"] if item["evidence_id"] == counter)
    analysis = analyze(runner.context, claims[-1:], ledger, policy_version=POLICY_VERSION)
    sent = {(item["atomic_group_id"], item["evidence_id"]) for item in payload["evidence"]}
    assert {(item.atomic_group_id, item.evidence_id) for item in analysis.requirements} <= sent
    assert runner.context.budget == original_budget
    assert any(event.kind == "context_scope_narrowed" for event in runner.events)


def test_single_oversized_claim_stops_without_model_call_and_keeps_requirements():
    runner, model, _, claims, _ = setup(limit=100, multiple=False)
    with pytest.raises(ContextLimit, match="context_protection_unsatisfied"):
        runner._generate(allow_tools=False)
    assert not model.inputs and not runner.model.attempts
    assert runner.workflow_state.active_claims == claims
    event = next(event for event in runner.events if event.kind == "context_blocked")
    assert event.review["unsatisfied_requirements"]
    assert event.stop_reason == "context_protection_unsatisfied"


def test_pending_reread_cannot_be_dropped_by_narrowing():
    runner, model, ledger, claims, _ = setup(limit=100)
    requirement = analyze(runner.context, claims[-1:], ledger,
                          policy_version=POLICY_VERSION).requirements[0]
    runner.pending_deliveries.append(requirement)
    with pytest.raises(ContextLimit):
        runner._generate(allow_tools=False)
    assert runner.pending_deliveries == [requirement]
    assert not model.inputs
    assert any(event.kind == "delivery_unsatisfied" for event in runner.events)


def test_candidate_revision_keeps_deferred_claims_and_report_lists_unfinished_scope():
    runner, _, _, claims, _ = setup()
    runner._generate(allow_tools=False)
    runner._remember(claims[-1].candidate)
    assert claims[0] in runner.workflow_state.deferred_claims
    assert claims[0] not in runner.workflow_state.active_claims
    # Resume the complete public run path; a blocked final request must still publish limits.
    runner.budget = None
    outcome = runner.run(DynamicStrategy())
    assert outcome.final_report is not None
    assert any(item.kind == "uncompleted_scope" and claims[0].claim_id in item.detail
               for item in outcome.final_report.investigation_limits)


def test_public_run_records_protection_failure_in_report_without_sending_partial_input():
    runner, model, _, _, _ = setup(limit=100, multiple=False)
    runner.budget = None
    outcome = runner.run(DynamicStrategy())
    assert outcome.stop_reason == "context_protection_unsatisfied"
    assert not model.inputs
    assert any(item.detail == "context_protection_unsatisfied"
               for item in outcome.final_report.investigation_limits)
