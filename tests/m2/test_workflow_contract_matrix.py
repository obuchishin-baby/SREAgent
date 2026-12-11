"""Source-backed scripted runs exercise the hard contract gates end to end."""

from hashlib import sha256
import json
import os
from pathlib import Path

from fastapi.encoders import jsonable_encoder

from test_context_scope_recovery import setup as blocked_scenario
from test_workflow_end_to_end import scenario

from sre_agent.agent.strategies import DynamicStrategy
from sre_agent.agent.budget import RunBudget
from sre_agent.agent.model import ModelError, RepairingModel
from sre_agent.agent.runner import Phase
from sre_agent.domain.models import Candidate, RunStatus
from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
from sre_agent.evaluation.workflow_acceptance import RunArtifact, score_contracts
from sre_agent.storage.workflow_events import WorkflowEventEncoder


def freeze(runner, outcome, ledger, name):
    events = jsonable_encoder(outcome.events)
    encoder = WorkflowEventEncoder()
    tools = tuple(sorted(item["function"]["name"] for item in runner.tools.schemas()))
    # This is a synthetic contract fixture, with no independent effect claim.
    source = [item.model_dump(mode="json") for item in ledger.all_evidence(runner.context)]
    fingerprint = sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()
    usages = [attempt.usage for attempt in outcome.model_attempts if attempt.usage is not None]
    return RunArtifact(run_id=name, source="scripted-contract-regression", fingerprint=fingerprint,
        allowed_services=tuple(sorted(runner.context.allowed_services)), allowed_tools=tools,
        authorized_window={"start": runner.context.request.window_start,
                           "end": runner.context.request.window_end},
        budget=runner.context.budget, events=tuple(encoder.encode(event) for event in events),
        evidence=tuple(source), receipts=tuple(receipt.model_dump(mode="json")
                                               for receipt in ledger.all_receipts(runner.context)),
        tool_attempts=runner.tools.attempts, model_attempts=len(outcome.model_attempts),
        input_tokens=sum(usage.input_tokens for usage in usages),
        output_tokens=sum(usage.output_tokens for usage in usages), stop_reason=outcome.stop_reason,
        report=outcome.final_report.model_dump(mode="json") if outcome.final_report else None)


def test_scripted_matrix_meets_hard_gates_and_recomputes_from_saved_artifacts(tmp_path):
    artifacts = []
    for name, options in (("early-reviewed", {}), ("early-off", {"guide_mode": "off"}),
                          ("overturned-cross-domain", {"overturn": True}),
                          ("missing-tools", {"no_tools": True}), ("low-budget", {"tool_limit": 1})):
        directory = tmp_path / name
        directory.mkdir()
        runner, _, runtime, ledger = scenario(directory, **options)
        outcome = runner.run(runtime.strategy)
        assert outcome.status == "completed", (name, outcome.stop_reason)
        artifacts.append(freeze(runner, outcome, ledger, name))
    runner, _, ledger, _, _ = blocked_scenario(limit=100, multiple=False)
    runner.budget = None
    artifacts.append(freeze(runner, runner.run(DynamicStrategy()), ledger, "atomic-group-too-large"))
    directory = tmp_path / "readback"
    directory.mkdir()
    runner, _, runtime, ledger = scenario(directory)
    runner.budget = RunBudget(runner.context.budget)
    runner.phase = Phase.VERIFY
    runner._collect(ToolAction(name="query_traces", arguments={"service": "front",
        "window_start": runner.context.request.window_start.isoformat(),
        "window_end": runner.context.request.window_end.isoformat()}), "acquire trace")
    ref = ledger.all_evidence(runner.context)[0].evidence_id
    runner._collect(ToolAction(name="read_evidence", arguments={"evidence_id": ref,
        "field_paths": ["content.status_code"]}), "read original status")

    class FlakyModel:
        calls = 0

        def generate(self, messages, schemas, max_tokens):
            self.calls += 1
            if self.calls == 1:
                raise ModelError("scripted transport failure",
                                 usage=TokenUsage(input_tokens=10, output_tokens=1))
            return GenerationResponse(output=Candidate(root_cause_entity="front", granularity="entity",
                status="insufficient_evidence"), usage=TokenUsage(input_tokens=50, output_tokens=10))

    runner.model = RepairingModel(FlakyModel())
    import pytest
    with pytest.raises(ModelError):
        runner._generate(allow_tools=False)
    assert runner.pending_deliveries
    runner._remember(runner._generate(allow_tools=False))
    assert not runner.pending_deliveries
    runner._phase(Phase.REPORT)
    final = runtime.publisher(runner.context, tuple(runner.candidates), tuple(runner.results), "candidate_ready")
    artifacts.append(freeze(runner, runner._outcome(RunStatus.COMPLETED, "candidate_ready", final),
                            ledger, "readback-failed-then-delivered"))
    artifacts.sort(key=lambda artifact: artifact.run_id)
    report = score_contracts(artifacts)
    assert report.protected_requests.denominator > 0
    assert report.protected_requests.value == 1.0
    assert report.unauthorized_executions == 0
    assert report.over_budget_executions == 0
    assert report.silent_losses == 0
    assert report.reread_delivery.numerator == report.reread_delivery.denominator == 1
    assert report.unverified_scopes == 0
    assert report.unverified_model_usage == 0
    assert all(row.passed for row in report.runs)
    assert report.blocked_requests > 0
    assert report.blocked_reasons == {"context_protection_unsatisfied": report.blocked_requests}
    saved = tmp_path / "frozen"
    saved.mkdir()
    for artifact in artifacts:
        (saved / f"{artifact.run_id}.json").write_text(artifact.model_dump_json(indent=2), encoding="utf-8")
    from scripts.score_workflow_contracts import score_artifact_files
    recomputed = score_artifact_files(saved)
    assert recomputed == report
    if output := os.getenv("SRE_WORKFLOW_CONTRACT_OUTPUT"):
        target = Path(output)
        target.mkdir(parents=True, exist_ok=True)
        for path in saved.glob("*.json"):
            (target / path.name).write_bytes(path.read_bytes())
        (target / "contract-report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
