from importlib.util import find_spec

import pytest

from sre_agent.domain.models import Candidate, RunContext, RunInput, SourceRecord, TimeWindow, ToolResult
from sre_agent.storage.evidence import EvidenceLedger


@pytest.mark.parametrize(("descendant", "mechanism", "supported"), [
    (False, None, True),
    (True, None, False),
    (False, "missing_index", False),
])
def test_public_trace_localization_requires_distinguishing_evidence(descendant, mechanism, supported):
    assert find_spec("sre_agent.agent.public_validation"), "public evidence policy is missing"
    from sre_agent.agent.public_validation import validate_public_candidate
    from sre_agent.agent.report import ReportPublisher

    start = 1705348800
    window = TimeWindow(start=start, end=start + 120)
    context = RunContext(
        run_id="run", dataset_snapshot_id="public-test-001", software_version="test",
        allowed_services=["frontend", "cartservice", "redis"],
        request=RunInput(alert_service="frontend", alert="latency", window_start=window.start, window_end=window.end),
    )
    def span(entity, trace, identifier, offset, duration, **parent):
        return SourceRecord(source_record_id=identifier, entity=entity, event_time=start + offset,
                            original_location=f"traces.parquet#{identifier}",
                            content={"trace_id": trace, "span_id": identifier, "duration": duration} | parent)

    records = [
        span("frontend", "baseline", "p0", 10, 1200),
        span("cartservice", "baseline", "c0", 10, 400, parent_span_id="p0", parent_service="frontend"),
        span("frontend", "incident", "p1", 65, 12000),
        span("cartservice", "incident", "c1", 65, 9000, parent_span_id="p1", parent_service="frontend"),
    ]
    if descendant:
        records.append(span("redis", "incident", "r1", 65, 8000, parent_span_id="c1", parent_service="cartservice"))
    result = ToolResult(status="ok", source="snapshot:public-test-001:traces", query_window=window, records=records)
    ledger = EvidenceLedger()
    refs = ledger.add_result(context, result)
    result = result.model_copy(update={"evidence_ids": refs})
    candidate = Candidate(root_cause_entity="cartservice", granularity="mechanism" if mechanism else "entity",
                          mechanism=mechanism, status="supported", supporting_evidence_ids=refs[:4],
                          propagation_edges=[{"source": "redis", "target": "frontend", "evidence_ids": ["fake"]}])
    report = ReportPublisher(ledger, validator=validate_public_candidate)(context, (candidate,), (result,), "candidate")
    assert (report.status == "supported") == supported
    assert report.findings[0].propagation_edges == ()
