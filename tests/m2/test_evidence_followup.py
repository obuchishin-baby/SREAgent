import json
from datetime import timedelta

import pytest

from sre_agent.agent.model import PROMPT_VERSION
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.domain.models import BudgetConfig, Candidate, TimeWindow
from sre_agent.domain.ports import GenerationResponse, TokenUsage
from sre_agent.evaluation.public_batch import _run_case
from sre_agent.tools.public_data import TEST_SOURCE, metric_records, record
from sre_agent.tools.snapshots import SnapshotReader


def trace_case(root, child_duration, *, linked=True, unit="ms"):
    window = TimeWindow(start=1700000000, end=1700000120)
    services = ["edge", "middle", "storage"]
    case = {"case_id": "c", "allowed_services": services, "window": window.model_dump(mode="json"),
            "modalities": {"metrics": "available", "traces": "available"}}
    (root / "manifest.json").write_text(json.dumps({"source": TEST_SOURCE, "cases": [case]}))
    directory = root / "c"
    directory.mkdir()
    samples, spans = [], []
    for i, offset in enumerate((10, 70)):
        samples.append({"time": 1700000000 + offset, "edge_latency-90": (1, 10)[i],
                        "middle_latency-90": (1, 8)[i], "storage_latency-90": (1, 5)[i]})
        when = window.start + timedelta(seconds=offset)
        common = {"trace_id": str(i), "duration_unit": unit}
        spans.append(record("traces", len(spans), "edge", when, common | {
            "span_id": "p", "duration": (20, 100)[i]}))
        # Two overlapping calls to the same child must not double its contribution.
        for span_id in ("a", "b"):
            spans.append(record("traces", len(spans), "middle", when + timedelta(milliseconds=2),
                                common | {"span_id": span_id, "duration": (10, child_duration)[i],
                                          "parent_service": "edge", "parent_span_id": "p" if linked else "x"}))
    for name, rows in (("metrics", metric_records(samples, window, set(services))), ("traces", spans)):
        (directory / f"{name}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    return SnapshotReader(root)


def run(reader, **limits):
    response = GenerationResponse(output=Candidate(root_cause_entity="edge", granularity="entity",
                                  status="insufficient_evidence"), usage=TokenUsage(input_tokens=50, output_tokens=10))
    return _run_case({"prompt_version": PROMPT_VERSION, "alert_service": "edge", "alert": "slow"},
                     reader, ScriptedModel([response] * 2), BudgetConfig(input_tokens=24000, **limits),
                     "c", "r", {"strategy": "B2-followup", "knowledge_mode": "off", "knowledge_version": None}, None)


@pytest.mark.parametrize("duration,target", [(40, "edge"), (90, "middle")])
def test_linked_growth_selects_service_and_cites_both_windows(tmp_path, duration, target):
    row = run(trace_case(tmp_path, duration))
    checks = [e for e in row["events"] if e["next_check"]]
    trace_checks = [e for e in checks if e["next_check"]["name"] == "query_traces"]
    assert len(trace_checks) == 4
    assert checks[-1]["next_check"]["arguments"]["service"] == target
    for event in trace_checks:
        assert all(ref in checks[-1]["purpose"] for ref in event["result"]["evidence_ids"])


@pytest.mark.parametrize("kwargs", [{"linked": False}, {"unit": "unknown"}])
def test_inconclusive_trace_checks_third_ranked_service(tmp_path, kwargs):
    row = run(trace_case(tmp_path, 90, **kwargs))
    checks = [e for e in row["events"] if e["next_check"]]
    assert checks and checks[-1]["next_check"]["arguments"]["service"] == "storage"
    assert checks[-1]["result"]["records"][0]["entity"] == "storage"


@pytest.mark.parametrize("disk,expected", [([0, 9], "rose_from_zero"), ([3, 3], "unchanged"),
                                           ([None, 9], "missing_baseline")])
def test_secondary_metric_checked_only_with_observed_change(tmp_path, disk, expected):
    reader = trace_case(tmp_path, 90)
    samples = []
    for i in range(2):
        item = {"time": 1700000010 + 60*i, "edge_cpu": (2, 40)[i]}
        if disk[i] is not None:
            item["edge_diskio"] = disk[i]
        samples.append(item)
    window = TimeWindow.model_validate(reader.cases["c"]["window"])
    (tmp_path/"c/metrics.jsonl").write_text("".join(json.dumps(r)+"\n" for r in metric_records(samples, window, {"edge"})))
    row = run(reader)
    checks = [e for e in row["events"] if e["next_check"]]
    summaries = [e["result"] for e in checks if e["next_check"]["name"] == "inspect_metric_changes"]
    assert len(summaries) == 1
    details = {r["content"]["signal"]: (r["content"], ref) for r,ref in
               zip(summaries[0]["records"], summaries[0]["evidence_ids"], strict=True)}
    content, ref = details["diskio"]
    assert content["change_status"] == expected and content["before"] == disk[0] and content["after"] == disk[1]
    assert ref in " ".join(row["report"]["follow_up"])
    hits = [e for e in checks if e["next_check"]["arguments"].get("signal") == "diskio"]
    assert bool(hits) == (expected == "rose_from_zero")
    assert ("edge_diskio" in row["candidate_ranks"]) == bool(hits)


def test_exhausted_budget_records_pending_third_service(tmp_path):
    row = run(trace_case(tmp_path, 90, linked=False), tool_attempts=7)
    assert row["stop_reason"] == "tool_attempt_limit" and row["tool_attempts"] == 7
    assert any(e["kind"] == "pending" and e["next_check"]["arguments"]["service"] == "storage"
               for e in row["events"])


def test_scoring_separates_preselection_inspection_and_raw_choice():
    from sre_agent.evaluation.labels import CaseLabel
    from sre_agent.evaluation.scoring import score_method

    label = CaseLabel(case_id="c", group="g", service="db", indicator="db_latency")
    query = {"name": "query_metrics", "arguments": {"service": "db", "signal": "latency-90"}}
    r = {"case_id": "c", "method": "B2-followup", "status": "completed", "candidate_ranks": ["db_latency"],
         "initial_ranks": ["edge_cpu", "app_cpu", "db_cpu"], "raw_candidate": {"root_cause_entity": "edge"},
         "events": [{"next_check": query, "result": {"status": "ok", "records": [
             {"entity": "db", "content": {"signal": "latency-90"}}]}}]}
    failed = dict(r, repeat=2, status="failed", raw_candidate=None, events=[
        {"next_check": query, "result": {"status": "empty", "records": []}}])
    s = score_method([label], [r, failed], repeats=2)
    assert s["runs"][0].get("initial_service_rank") == 3
    assert s["runs"][0]["initial_indicator_rank"] is None
    assert s["effective_indicator_inspection"]["rate"] == 0.5
    assert s["raw_service_hit"]["rate"] == 0 and s["raw_indicator_hit"]["rate"] == 0
    assert s["coverage"]["rate"] == 0 and s["mechanism_hit"]["rate"] is None


def test_paired_entry_scores_both_new_group_slots(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    from sre_agent.evaluation.public_batch import run_batch

    root = Path(__file__).resolve().parents[2]
    entry = subprocess.run([sys.executable, "scripts/evaluate_public.py", "--evidence-followup", "--live", "--plan"],
                           cwd=root, text=True, capture_output=True)
    assert entry.returncode == 0, entry.stderr
    commands = json.loads(entry.stdout)
    assert [next(arg for arg in cmd if arg.endswith(".jsonl")) for cmd in commands[-2:]] == [
        "/eval/results/B2-ranked.jsonl", "/eval/results/B2-followup.jsonl"]
    manifest = json.loads((root / "evaluation/public/evidence_followup.json").read_bytes())
    cid, = manifest["cases"]
    reader = trace_case(tmp_path, 90)
    reader.cases[cid] = reader.cases.pop("c")
    (tmp_path / "c").rename(tmp_path / cid)
    manifest["alert_service"] = "edge"
    response = GenerationResponse(output=Candidate(root_cause_entity="edge", granularity="entity",
                                  status="insufficient_evidence"), usage=TokenUsage(input_tokens=50, output_tokens=10))
    summary = run_batch(manifest, reader, tmp_path, ScriptedModel([response]*4), boundary={
        "observations": manifest["observation_files"], "knowledge": manifest["reviewed_knowledge_files"]})
    assert summary["finished"] == 2 and summary["failed"] == 0
