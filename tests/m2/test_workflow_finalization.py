"""Business reports preserve observed facts and the limits of one shared run."""

import pytest

from test_runtime_profile import external_runtime

from sre_agent.agent.budget import RunBudget
from sre_agent.agent.report import ReportPublisher
from sre_agent.domain.investigation import CapabilityCatalog
from sre_agent.domain.models import BudgetConfig, Candidate, FinalReport
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry


def test_action_gate_reserves_two_model_inputs_outputs_and_time():
    config = BudgetConfig(input_tokens=100, output_tokens=10, total_tokens=200,
        generation_requests=3, execution_seconds=60, model_timeout_seconds=5,
        tool_timeout_seconds=3)
    budget = RunBudget(config, clock=lambda: 0, started_at=0)
    assert budget.can_start_action([]) is False
    expanded = RunBudget(config.model_copy(update={"total_tokens": 220}),
                         clock=lambda: 0, started_at=0)
    assert expanded.can_start_action([]) is True


def test_new_report_exposes_cited_observations_and_actual_limits(tmp_path):
    scope, reader = external_runtime(tmp_path)
    ledger = EvidenceLedger()
    tools = ToolRegistry(scope, reader, ledger=ledger)
    capabilities = CapabilityCatalog.from_runtime(scope, tools, reader)
    result = tools.dispatch("query_traces", {"service": scope.request.alert_service,
        "window_start": scope.request.window_start.isoformat(),
        "window_end": scope.request.window_end.isoformat()})
    assert result.evidence_ids
    report = ReportPublisher(ledger, workflow=True, capabilities=capabilities)(
        scope, (), (result,), "tool_attempt_limit")
    assert report.workflow_schema_version == "business-report-v1"
    assert report.observations and report.observations != "not_recorded"
    assert {item.evidence_id for item in report.observations} <= set(result.evidence_ids)
    assert all(item.entity and item.source_record_id for item in report.observations)
    assert any(item.kind == "budget" and item.detail == "tool_attempt_limit"
               for item in report.investigation_limits)
    assert report.status == "insufficient_evidence"


def test_old_report_missing_workflow_fields_reads_as_not_recorded(tmp_path):
    scope, _ = external_runtime(tmp_path)
    legacy = ReportPublisher(EvidenceLedger())(scope, (), (), "candidate_ready")
    loaded = FinalReport.model_validate(legacy.model_dump(exclude={
        "workflow_schema_version", "observations", "investigation_limits"}))
    assert loaded.workflow_schema_version == "not_recorded"
    assert loaded.observations == "not_recorded"
    assert loaded.investigation_limits == "not_recorded"


def test_overturned_candidate_is_not_published_as_supported(tmp_path):
    scope, _ = external_runtime(tmp_path)
    first = Candidate(root_cause_entity="edge", granularity="entity", status="supported")
    overturned = Candidate(root_cause_entity="middle", granularity="entity",
                            status="insufficient_evidence", gaps=("counterevidence remains",))
    report = ReportPublisher(EvidenceLedger(), workflow=True)(
        scope, (first, overturned), (), "candidate_ready")
    assert len(report.findings) == 1
    assert report.findings[0].root_cause_entity == "middle"
    assert report.findings[0].status == "insufficient_evidence"
    assert report.unresolved_issues
