"""Scripted public runs exercise routing and publication without network calls."""

import json

import pytest

from test_external_validation import external_case

from sre_agent.agent.runner import InvestigationRunner
from sre_agent.agent.runtime import RuntimeConfig, build_runtime
from sre_agent.domain.models import Candidate, DiagnosisStatus
from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.snapshots import SnapshotReader


def scenario(tmp_path, *, guide_mode="reviewed", overturn=False, no_tools=False, tool_limit=16):
    scope, _, traces, original = external_case()
    budget = scope.budget.model_copy(update={"input_tokens": 24_000, "total_tokens": 300_000,
                                           "tool_attempts": tool_limit})
    scope = scope.model_copy(update={"budget": budget})
    case = {"case_id": scope.dataset_snapshot_id, "allowed_services": sorted(scope.allowed_services),
        "window": traces.query_window.model_dump(mode="json"),
        "modalities": {"traces": "unavailable" if no_tools else "available",
                       "logs": "unavailable" if no_tools else "available", "metrics": "unavailable"}}
    (tmp_path / "manifest.json").write_text(json.dumps({
        "source": "ops-lite-telemetry-v1", "cases": [case]}), encoding="utf-8")
    directory = tmp_path / scope.dataset_snapshot_id
    directory.mkdir()
    log = traces.records[-1].model_copy(update={"source_record_id": "return-log",
        "content": {"message": "Connection returned; errors persist", "event": "return"}})
    for modality, rows in (("traces", traces.records), ("logs", (log,))):
        (directory / f"{modality}.jsonl").write_text(
            "".join(row.model_dump_json() + "\n" for row in rows), encoding="utf-8")
    reader = SnapshotReader(tmp_path)
    ledger = EvidenceLedger()
    runtime = build_runtime(scope, reader, ledger, RuntimeConfig(version="business-investigation-v1",
        source_version=reader.source, prompt_version=scope.software_version,
        strategy="B2-coverage", guide_mode=guide_mode, budget=budget))
    window = {"window_start": scope.request.window_start.isoformat(),
              "window_end": scope.request.window_end.isoformat()}

    class Model:
        def __init__(self):
            self.calls = 0
            self.inputs = []

        def generate(self, messages, schemas, max_tokens):
            self.calls += 1
            self.inputs.append(messages)
            if no_tools or (not schemas and not ledger.all_evidence(scope)):
                output = Candidate(root_cause_entity="front", granularity="entity",
                    status="insufficient_evidence", gaps=("No authorized telemetry",))
            elif self.calls == 1:
                output = ToolAction(name="get_dependencies", arguments={"service": "front"})
            elif self.calls == 2:
                output = ToolAction(name="query_traces", arguments={"service": "app", **window})
            elif overturn and self.calls == 3:
                output = ToolAction(name="search_logs", arguments={"service": "app", **window})
            elif overturn and self.calls == 5:
                # Resolve the rebuttal by checking a distinct incident-only trace window.
                output = ToolAction(name="query_traces", arguments={"service": "app", **window,
                    "window_start": traces.records[-1].event_time.isoformat()})
            else:
                refs = tuple(record.evidence_id for record in ledger.all_evidence(scope)
                             if record.source.endswith(":traces"))
                counters = tuple(record.evidence_id for record in ledger.all_evidence(scope)
                                 if record.source.endswith(":logs")) if overturn else ()
                output = original.model_copy(update={"supporting_evidence_ids": refs,
                    "propagation_edges": (original.propagation_edges[0].model_copy(
                        update={"evidence_ids": refs}),), "counter_evidence_ids": counters,
                    "status": (DiagnosisStatus.INSUFFICIENT_EVIDENCE if overturn and self.calls >= 6
                               else DiagnosisStatus.SUPPORTED),
                    "gaps": ("Acquired counterevidence remains applicable",) if overturn else ()})
            return GenerationResponse(output=output,
                usage=TokenUsage(input_tokens=100, output_tokens=20))

    model = Model()
    runner = InvestigationRunner(scope, runtime.tools, model, runtime.publisher,
        **runtime.runner_kwargs(scope, ledger))
    return runner, model, runtime, ledger


@pytest.mark.parametrize("guide_mode", ["reviewed", "off"])
def test_early_confirmation_and_no_guide_paths_finish_without_extra_collection(tmp_path, guide_mode):
    runner, model, runtime, _ = scenario(tmp_path, guide_mode=guide_mode)
    outcome = runner.run(runtime.strategy)
    assert outcome.status == "completed"
    assert outcome.final_report.status == "supported"
    assert model.calls == 3
    assert runtime.tools.attempts <= runner.context.budget.tool_attempts
    assert not any(event.kind == "check_rejected" for event in outcome.events)
    assert any(event.kind == "check" and event.next_check.name == "query_traces"
               and event.next_check.arguments["service"] == "app" for event in outcome.events)


def test_hypothesis_overturned_then_cross_domain_check_keeps_one_budget(tmp_path):
    runner, model, runtime, _ = scenario(tmp_path, overturn=True)
    budget = runner.context.budget
    outcome = runner.run(runtime.strategy)
    assert outcome.status == "completed"
    assert outcome.final_report.status == "insufficient_evidence"
    assert outcome.raw_candidate.counter_evidence_ids
    assert any(event.kind == "route" and event.review["activity"] == "cross_domain"
               and event.review["reason"] == "contradiction" for event in outcome.events)
    assert any(event.kind == "check" and event.next_check.name == "search_logs"
               and event.result.records for event in outcome.events)
    assert runner.context.budget == budget
    assert model.calls <= budget.generation_requests
    assert runtime.tools.attempts <= budget.tool_attempts


def test_missing_capabilities_finish_without_probing_unavailable_tools(tmp_path):
    runner, model, runtime, _ = scenario(tmp_path, no_tools=True)
    outcome = runner.run(runtime.strategy)
    assert outcome.status == "completed"
    assert runtime.tools.attempts == 0
    assert model.calls <= 3
    assert outcome.final_report.status == "insufficient_evidence"
    assert any(item.kind == "capability" for item in outcome.final_report.investigation_limits)
