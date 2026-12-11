import json

import pytest

from test_evidence_followup import trace_case
from sre_agent.agent.model import PROMPT_VERSION
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.domain.models import BudgetConfig, Candidate
from sre_agent.domain.ports import GenerationResponse, TokenUsage
from sre_agent.evaluation.public_batch import _run_case


@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("missing_after",[False,True])
def test_discovers_and_checks_downstream_outside_ranking(tmp_path, linked, missing_after):
    reader = trace_case(tmp_path, 90, linked=linked, unit="unknown")
    path = tmp_path / "c/traces.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        if row["entity"] == "middle":
            row["entity"] = "hidden"
    if missing_after:
        rows=[r for r in rows if not (r["entity"]=="hidden" and r["content"]["trace_id"]=="1")]
    path.write_text("".join(json.dumps(r)+"\n" for r in rows))
    reader.cases["c"]["allowed_services"].append("hidden")
    response = GenerationResponse(output=Candidate(root_cause_entity="edge", granularity="entity",
        status="insufficient_evidence"), usage=TokenUsage(input_tokens=50, output_tokens=10))
    row = _run_case({"prompt_version": PROMPT_VERSION, "alert_service": "edge", "alert": "slow"},
        reader, ScriptedModel([response]*2), BudgetConfig(input_tokens=24000), "c", "r",
        {"strategy": "B2-dependency", "knowledge_mode": "off", "knowledge_version": None}, None)
    events = [e for e in row["events"] if e["next_check"]]
    relations = [e for e in events if e["next_check"]["name"] == "get_dependencies"]
    assert len(relations) == 1
    assert relations[0]["result"]["status"] == ("ok" if linked else "empty")
    checks = [e for e in events if e["next_check"]["name"] == "query_traces"
              and e["next_check"]["arguments"]["service"] == "hidden"]
    assert bool(checks) == linked
    if linked:
        r = relations[0]["result"]["records"][0]
        assert r["content"]["before_count"] == 2
        assert r["content"]["after_count"] == (0 if missing_after else 2)
        assert len(r["content"]["source_record_ids"]) == (3 if missing_after else 6)


@pytest.mark.parametrize("mutation", ["duplicate", "outside", "cross_window", "empty"])
def test_dependency_edges_require_unique_authorized_same_window_pairs(tmp_path, mutation):
    from sre_agent.domain.models import RunContext, RunInput
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry

    reader = trace_case(tmp_path, 90, unit="unknown")
    path = tmp_path/"c/traces.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if mutation == "duplicate":
        rows += [r.copy() for r in rows if r["entity"] == "edge"]
    elif mutation == "cross_window":
        for r in rows:
            if r["entity"] == "edge":
                r["event_time"] = "2023-11-14T22:13:21+00:00"
            else:
                r["event_time"] = "2023-11-14T22:14:31+00:00"
    elif mutation == "empty":
        rows = []
    path.write_text("".join(json.dumps(r)+"\n" for r in rows))
    w = reader.cases["c"]["window"]
    allowed = {"edge"} if mutation == "outside" else {"edge", "middle", "storage"}
    ctx = RunContext(run_id="r", dataset_snapshot_id="c", software_version="test", allowed_services=allowed,
        request=RunInput(alert_service="edge",alert="slow",window_start=w["start"],window_end=w["end"]))
    tools = ToolRegistry(ctx, reader, ledger=EvidenceLedger(), ranked=True, followup=True)
    assert "get_dependencies" in {s["function"]["name"] for s in tools.schemas()}
    assert tools.dispatch("get_dependencies", {"service":"edge"}).status == "empty"
    assert tools.dispatch("get_dependencies", {"service":"forbidden"}).status == "rejected"


def test_dependency_readback_truncation_and_timeout(tmp_path):
    from sre_agent.domain.models import RunContext, RunInput
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry
    reader = trace_case(tmp_path,90)
    reader.cases["c"]["truncated_modalities"] = ["traces"]
    w = reader.cases["c"]["window"]
    ctx = RunContext(run_id="r", dataset_snapshot_id="c", software_version="test",
        allowed_services={"edge","middle","storage"},
        request=RunInput(alert_service="edge",alert="slow",window_start=w["start"],window_end=w["end"]))
    tools = ToolRegistry(ctx,reader,ledger=EvidenceLedger(),ranked=True,followup=True)
    result = tools.dispatch("get_dependencies",{"service":"edge"})
    assert result.truncated and result.source_sampled and result.status == "ok"
    assert tools.dispatch("read_evidence",{"evidence_id":result.evidence_ids[0]}).records == result.records
    ticks = iter(range(100))
    reader.clock = lambda: next(ticks)*10
    assert tools.dispatch("get_dependencies",{"service":"edge"}).status == "timeout"


def test_dependency_pairing_stops_when_scan_finishes_after_deadline(tmp_path):
    from sre_agent.tools.dependencies import get_dependencies
    from sre_agent.domain.models import RunContext,RunInput
    reader = trace_case(tmp_path,90)
    # Deadline expires after the last row is read but before matching begins.
    ticks = iter([0]*7+[10]*10)
    reader.clock = lambda: next(ticks)
    w=reader.cases["c"]["window"]
    ctx=RunContext(run_id="r",dataset_snapshot_id="c",software_version="test",
        allowed_services={"edge","middle","storage"},request=RunInput(alert_service="edge",alert="slow",
        window_start=w["start"],window_end=w["end"]))
    assert get_dependencies(reader,ctx,"edge").status == "timeout"


def test_dependency_budget_stop_keeps_pending_query(tmp_path):
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.report import ReportPublisher
    from sre_agent.domain.models import RunContext, RunInput
    from sre_agent.tools.registry import ToolRegistry
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.agent.strategies import DynamicStrategy
    from sre_agent.domain.ports import ToolAction
    reader=trace_case(tmp_path,90)
    w=reader.cases["c"]["window"]
    ctx=RunContext(run_id="r",dataset_snapshot_id="c",software_version="test",
        allowed_services={"edge","middle","storage"},budget=BudgetConfig(tool_attempts=4),
        request=RunInput(alert_service="edge",alert="slow",window_start=w["start"],window_end=w["end"]))
    ledger=EvidenceLedger()
    tools=ToolRegistry(ctx,reader,ledger=ledger,ranked=True,followup=True)
    runner=InvestigationRunner(ctx,tools,ScriptedModel([]),ReportPublisher(ledger))
    # Remove the linked target from the initial ranking while keeping it authorized.
    p=tmp_path/"c/metrics.jsonl"
    p.write_text("".join(l+"\n" for l in p.read_text().splitlines() if json.loads(l)["entity"]!="middle"))
    row=runner.run(DynamicStrategy(ToolAction(name="rank_metrics",arguments={}),True,True))
    assert row.stop_reason=="tool_attempt_limit"
    assert any(e.kind=="pending" and e.next_check.arguments["service"]=="middle" for e in row.events)
