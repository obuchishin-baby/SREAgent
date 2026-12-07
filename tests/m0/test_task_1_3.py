from datetime import timedelta, timezone
from importlib.util import find_spec

import pytest
from pydantic import ValidationError


def test_domain_contract_is_discoverable():
    assert find_spec("sre_agent.domain") is not None, "domain package is not implemented"


@pytest.fixture
def domain():
    from sre_agent.domain import models

    return models


@pytest.fixture
def alert_fields():
    return {
        "alert_service": "checkout",
        "alert": "database pool exhausted",
        "window_start": "2026-12-01T12:00:00+08:00",
        "window_end": "2026-12-01T13:00:00+08:00",
    }


@pytest.mark.parametrize("field", ["allowed_services", "dataset_snapshot_id", "budget"])
def test_public_input_rejects_server_fields(domain, alert_fields, field):
    with pytest.raises(ValidationError, match="extra_forbidden"):
        domain.RunInput.model_validate(alert_fields | {field: "untrusted"})


def test_public_input_normalizes_an_hour_window_to_utc(domain, alert_fields):
    request = domain.RunInput.model_validate(alert_fields)
    assert request.window_start.tzinfo is timezone.utc
    assert request.window_start.hour == 4
    assert request.window_end - request.window_start == timedelta(hours=1)


@pytest.mark.parametrize("end", [
    "2026-12-01T13:00:00",
    "2026-12-01T12:00:00+08:00",
    "2026-12-01T11:59:59+08:00",
    "2026-12-01T13:00:01+08:00",
])
def test_public_input_rejects_invalid_time_windows(domain, alert_fields, end):
    with pytest.raises(ValidationError):
        domain.RunInput.model_validate(alert_fields | {"window_end": end})


def test_context_freezes_trusted_authorization_and_budget(domain, alert_fields):
    permissions = ["checkout", "database"]
    context = domain.RunContext(
        run_id="run-001", request=domain.RunInput(**alert_fields),
        dataset_snapshot_id="snap-001", allowed_services=permissions,
        software_version="0.1.0", knowledge_version=None,
    )
    permissions.append("private")
    assert context.allowed_services == frozenset({"checkout", "database"})
    assert context.budget.execution_seconds == 180
    assert context.budget.tool_attempts == 16
    with pytest.raises(ValidationError, match="frozen_instance"):
        context.dataset_snapshot_id = "other"
    with pytest.raises(ValidationError, match="frozen_instance"):
        context.budget.tool_attempts = 100


def test_context_requires_the_alert_service_to_be_authorized(domain, alert_fields):
    with pytest.raises(ValidationError, match="alert_service"):
        domain.RunContext(
            run_id="run-001", request=domain.RunInput(**alert_fields),
            dataset_snapshot_id="snap-001", allowed_services=["database"], software_version="0.1.0",
        )


@pytest.mark.parametrize(("granularity", "details"), [
    ("indicator", {}),
    ("mechanism", {"indicator": "pool_saturation"}),
    ("entity", {"mechanism": "missing_index"}),
])
def test_finding_cannot_misrepresent_its_granularity(domain, granularity, details):
    with pytest.raises(ValidationError, match="granularity"):
        domain.Finding(rank=1, root_cause_entity="database", granularity=granularity,
                       status="insufficient_evidence", **details)


def test_report_preserves_multiple_ranked_findings_and_separate_knowledge_refs(domain):
    confirmed = domain.Finding(
        rank=1, root_cause_entity="database", granularity="mechanism", mechanism="missing_index",
        status="supported", supporting_evidence_ids=["evidence-001"],
    )
    uncertain = domain.Finding(
        rank=2, root_cause_entity="checkout", granularity="indicator", indicator="pool_saturation",
        status="insufficient_evidence", counter_evidence_ids=["evidence-002"],
    )
    report = domain.FinalReport(
        alert_summary="pool exhausted", checked_services=["checkout", "database"],
        findings=[confirmed, uncertain], status="supported", stop_reason="sufficient_evidence",
        knowledge_refs=[domain.KnowledgeRef(knowledge_ref="kb-1", document_id="pool",
                                           version="v1", section="Checks")],
    )
    assert [finding.rank for finding in report.findings] == [1, 2]
    assert report.knowledge_refs[0].knowledge_ref == "kb-1"
    assert report.findings[0].supporting_evidence_ids == ("evidence-001",)
    with pytest.raises(ValidationError, match="rank"):
        domain.FinalReport(**(report.model_dump() | {"findings": [confirmed, confirmed]}))
    with pytest.raises(ValidationError, match="status"):
        domain.FinalReport(**(report.model_dump() | {"status": "failed"}))
    with pytest.raises(ValidationError, match="status"):
        domain.FinalReport(**(report.model_dump() | {"findings": [uncertain]}))
    assert domain.RunStatus.COMPLETED.value == "completed"
    assert domain.RunStatus.FAILED.value == "failed"


def test_evidence_keeps_run_scope_and_stable_source_mapping(domain, alert_fields):
    evidence = domain.Evidence(
        evidence_id="evidence-001", run_id="run-001", source_record_id="log-013",
        source="logs", entity="database", event_time=alert_fields["window_start"],
        query_window={"start": alert_fields["window_start"], "end": alert_fields["window_end"]},
        coverage={"observed": 2, "expected": 4}, truncated=True,
        content={"message": "redacted"}, original_location="source-01:13",
    )
    assert evidence.event_time.tzinfo is timezone.utc
    assert evidence.model_dump()["source_record_id"] == "log-013"
    assert evidence.query_window.start <= evidence.event_time < evidence.query_window.end
    assert evidence.coverage.observed == 2
    with pytest.raises(ValidationError, match="event_time"):
        domain.Evidence(**(evidence.model_dump() | {"event_time": None}))


def test_candidate_preserves_gaps_and_keeps_tool_results_typed(domain):
    candidate = domain.Candidate(
        root_cause_entity="database", granularity="entity", status="insufficient_evidence",
        supporting_evidence_ids=("ev-001",), gaps=("need pool metrics",), rationale="only logs",
    )
    assert candidate.gaps == ("need pool metrics",)
    with pytest.raises(ValidationError, match="extra_forbidden"):
        domain.Candidate(**(candidate.model_dump() | {"allowed_services": ["private"]}))
    unavailable = domain.ToolResult(status="unavailable", source="logs", error="not collected")
    assert unavailable.records == ()
    assert unavailable.status.value == "unavailable"


def test_domain_ports_separate_generation_tools_and_embedding(domain):
    from sre_agent.domain.ports import EmbeddingPort, GenerationPort, ToolPort

    assert hasattr(GenerationPort, "generate") and not hasattr(GenerationPort, "embed")
    assert hasattr(EmbeddingPort, "embed") and not hasattr(EmbeddingPort, "generate")
    assert hasattr(ToolPort, "execute")
    assert set(domain.ToolStatus) == {"ok", "empty", "unavailable", "timeout", "error", "rejected"}
