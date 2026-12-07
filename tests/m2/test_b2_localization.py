import json

import pytest

from sre_agent.agent.model import PROMPT_VERSION
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.domain.models import BudgetConfig, Candidate
from sre_agent.domain.ports import GenerationResponse, TokenUsage
from sre_agent.evaluation.public_batch import _run_case
from sre_agent.tools.public_data import TEST_SOURCE, metric_records
from sre_agent.tools.snapshots import SnapshotReader
from sre_agent.domain.models import TimeWindow


def snapshot(root, backend, *, reverse=False, baseline=True, empty=False):
    window = TimeWindow(start=1700000000, end=1700000120)
    case = {"case_id": "case", "allowed_services": ["front", backend, "other"],
            "window": window.model_dump(mode="json"), "modalities": {"metrics": "available"}}
    (root / "manifest.json").write_text(json.dumps({"source": TEST_SOURCE, "cases": [case]}))
    (root / "case").mkdir()
    samples = []
    for offset in (0, 20, 65, 85):
        row = {"time": 1700000000 + offset, "other_cpu": 2, "front_cpu": 3,
               "excluded_cpu": 100000 if offset >= 60 else 1}
        if baseline or offset >= 60:
            row[backend + "_latency-90"] = 12 if offset >= 60 else 1
            row[backend + "_diskio"] = 300 if offset >= 60 else 0
        samples.append(row)
    rows = list(metric_records(samples, window, {*case["allowed_services"], "excluded"}))
    if reverse:
        rows.reverse()
    (root / "case/metrics.jsonl").write_text("" if empty else "".join(json.dumps(r)+"\n" for r in rows))
    return SnapshotReader(root)


def replay(reader, **limits):
    response = GenerationResponse(output=Candidate(root_cause_entity="front", granularity="entity",
                                  status="insufficient_evidence"), usage=TokenUsage(input_tokens=100, output_tokens=30))
    return _run_case({"prompt_version": PROMPT_VERSION, "alert_service": "front", "alert": "slow"},
                     reader, ScriptedModel([response, response]), BudgetConfig(input_tokens=24000, **limits),
                     "case", "r1", {"strategy": "B2-ranked", "knowledge_mode": "off", "knowledge_version": None}, None)


@pytest.mark.parametrize("backend,reverse", [("beta", False), ("zulu", True)])
def test_rank_guides_real_service_query(tmp_path, backend, reverse):
    result = replay(snapshot(tmp_path, backend, reverse=reverse))
    checks = [e for e in result["events"] if e["next_check"]]
    assert [e["next_check"]["name"] for e in checks] == ["rank_metrics", "query_metrics"]
    assert {r["entity"] for r in checks[0]["result"]["records"]} <= {"front", backend, "other"}
    assert checks[1]["next_check"]["arguments"]["service"] == backend
    assert checks[1]["result"]["records"][0]["content"]["value"] == 12


def test_empty_scan_and_one_tool_budget(tmp_path):
    row = replay(snapshot(tmp_path, "beta"), tool_attempts=1)
    assert row["stop_reason"] == "tool_attempt_limit" and row["tool_attempts"] == 1
    (tmp_path / "case/metrics.jsonl").write_text("")
    row = replay(SnapshotReader(tmp_path))
    assert row["tool_attempts"] == 1
    assert next(e["result"]["status"] for e in row["events"] if e["result"]) == "empty"


@pytest.mark.parametrize("baseline", [True, False])
def test_compacted_ranking_can_be_read_back(tmp_path, baseline):
    from sre_agent.agent.context import build_context, estimate_tokens
    from sre_agent.domain.models import RunContext, RunInput
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry

    reader = snapshot(tmp_path, "beta", baseline=baseline)
    context = RunContext(run_id="r", software_version="test", dataset_snapshot_id="case",
                         allowed_services={"front", "beta", "other"}, request=RunInput(
                             alert="slow", alert_service="front", window_start=1700000000, window_end=1700000120))
    tools = ToolRegistry(context, reader, ledger=EvidenceLedger(), ranked=True)
    rank = tools.dispatch("rank_metrics", {})
    full = build_context(context, "collect", [], [rank], [], limit=24000)
    messages = build_context(context, "collect", [], [rank], [], limit=estimate_tokens(full, [])-1)
    state = json.loads(messages[-1]["content"])
    assert state["compacted"]
    summary = state["observations"][0].get("ranked_metrics")
    assert summary, "ranked values lost in compacted model input"
    for item in summary:
        record = tools.dispatch("read_evidence", {"evidence_id": item["evidence_id"]}).records[0]
        for field in ("before", "after", "unit", "before_count", "after_count"):
            assert item[field] == record.content[field]
        assert item["unit"] == "unknown"
        assert item["before_count"] == (2 if baseline else 0)
        assert record.original_location == "metrics.jsonl"
        assert len(record.content["source_record_ids"]) == item["before_count"] + item["after_count"]


def test_correlated_disk_activity_stays_in_follow_up(tmp_path):
    row = replay(snapshot(tmp_path, "beta"))
    advice = " ".join(row["report"]["follow_up"])
    assert "beta" in advice and "latency-90" in advice and "diskio" in advice
    assert "ev-" in advice
    assert row["report"]["status"] == "insufficient_evidence"


def test_score_candidates_separately_from_findings_and_empty_queries():
    from sre_agent.evaluation.labels import CaseLabel
    from sre_agent.evaluation.scoring import score_method

    label = CaseLabel(case_id="c", group="g", service="db", indicator="db_latency")
    row = {"case_id": "c", "method": "B2-ranked", "status": "completed", "actual_model_attempts": 2,
           "candidate_ranks": ["db_diskio", "db_latency"], "report": {"status": "insufficient_evidence"},
           "events": [{"next_check": {"name": "rank_metrics", "arguments": {}}, "result": {"status": "ok"}},
                      {"next_check": {"name": "query_metrics", "arguments": {"service": "db"}},
                       "result": {"status": "empty", "records": []}}]}
    score = score_method([label], [row])
    assert score.get("candidate_service_ac", {}).get("1", {}).get("rate") == 1
    assert score["candidate_indicator_ac"]["1"]["rate"] == 0
    assert score["candidate_indicator_ac"]["3"]["rate"] == 1
    assert score["coverage"]["rate"] == 0 and score["mechanism_hit"]["rate"] is None
    assert score["effective_inspection"]["rate"] == 0
    row["events"][1]["result"] = {"status": "ok", "records": [{"entity": "db"}]}
    stop = dict(row, repeat=2, events=[], candidate_ranks=[], stop_reason="context_limit", actual_model_attempts=1)
    mixed = score_method([label], [row, stop], repeats=2)
    assert mixed["effective_inspection"]["rate"] == 0.5
    assert mixed["counts"]["expected_runs"] == 2
    assert mixed["budget_stops"] == {"context_limit": 1}
    assert mixed["runs"][1]["actual_model_attempts"] == 1


def test_single_case_pilot_entry_freezes_both_b2_methods(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    plan = subprocess.run([sys.executable, "scripts/evaluate_public.py", "--localization-pilot", "--live", "--plan"],
                          cwd=root, capture_output=True, text=True)
    assert plan.returncode == 0, plan.stderr
    commands = json.loads(plan.stdout)
    assert len(commands) == 5
    assert all(cmd[-2:] == ["--repeats", "1"] for cmd in commands[-2:])
    assert any("B2-ranked.jsonl" in arg for arg in commands[-1])
    from sre_agent.evaluation.public_batch import run_batch
    manifest = json.loads((root / "evaluation/public/localization_pilot.json").read_bytes())
    assert manifest["cases"] == ["public-test-002"]
    reader = snapshot(tmp_path, "beta")
    reader.cases["public-test-002"] = reader.cases.pop("case")
    (tmp_path / "case").rename(tmp_path / "public-test-002")
    manifest["alert_service"] = "front"
    model = ScriptedModel([GenerationResponse(output=Candidate(root_cause_entity="front", granularity="entity",
                          status="insufficient_evidence"), usage=TokenUsage(input_tokens=50, output_tokens=10))]*4)
    summary = run_batch(manifest, reader, tmp_path, model, boundary={
        "observations": manifest["observation_files"], "knowledge": manifest["reviewed_knowledge_files"]})
    assert summary["finished"] == 2 and summary["failed"] == 0
    assert json.loads((tmp_path / "B2-ranked.jsonl").read_bytes())["candidate_ranks"] == ["beta_latency"]


def test_repeated_successful_evidence_read_ends_collection(tmp_path):
    from sre_agent.agent.budget import RunBudget
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.report import ReportPublisher
    from sre_agent.domain.models import RunContext, RunInput
    from sre_agent.domain.ports import ToolAction
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry

    reader = snapshot(tmp_path, "beta")
    context = RunContext(run_id="repeat", software_version="test", dataset_snapshot_id="case",
                         allowed_services={"front", "beta", "other"}, request=RunInput(
                             alert="slow", alert_service="front", window_start=1700000000, window_end=1700000120))
    ledger = EvidenceLedger()
    tools = ToolRegistry(context, reader, ledger=ledger, ranked=True)
    rank = tools.dispatch("rank_metrics", {})
    check = ToolAction(name="read_evidence", arguments={"evidence_id": rank.evidence_ids[0]})
    runner = InvestigationRunner(context, tools, ScriptedModel([]), ReportPublisher(ledger))
    runner.budget = RunBudget(context.budget)
    assert not runner._collect(check, "inspect once")
    first_attempts = tools.attempts
    assert runner._collect(check, "inspect again")
    assert tools.attempts == first_attempts


def test_unknown_mechanism_is_not_accepted_as_supported_candidate():
    from sre_agent.agent.model import DeepSeekModel, ModelProtocolError

    payload = {"choices": [{"message": {"tool_calls": [{"type": "function", "function": {
        "name": "submit_candidate", "arguments": json.dumps({
            "root_cause_entity": "beta", "indicator": "latency-90",
            "mechanism": "unresolved_no_mechanism_identified", "status": "supported",
        })}}]}}]}
    with pytest.raises(ModelProtocolError, match="invalid native function response") as error:
        DeepSeekModel._parse(payload, allow_tools=False)
    assert error.value.issue == "invalid_candidate_schema"


def test_revised_pilot_uses_new_manifest_and_results_directory():
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    plan = subprocess.run([sys.executable, "scripts/evaluate_public.py",
                           "--localization-pilot-v2", "--live", "--plan"],
                          cwd=root, capture_output=True, text=True)
    assert plan.returncode == 0, plan.stderr
    manifest = json.loads((root / "evaluation/public/localization_pilot_v2.json").read_bytes())
    assert manifest["version"] == "b2-localization-pilot-v2"
    assert manifest["cases"] == ["public-test-002"]
    commands = json.loads(plan.stdout)
    assert len(commands) == 5
    assert any("localization_pilot_v2.json" in part for part in commands[1])
    assert manifest["slots"] == ["public-test-002:B2:1", "public-test-002:B2-ranked:1"]


def test_holdout_plan_freezes_distinct_groups_and_three_repeats():
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, "scripts/evaluate_public.py",
                             "--localization-holdout", "--live", "--plan"],
                            cwd=root, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    manifest = json.loads((root / "evaluation/public/localization_holdout.json").read_bytes())
    pilot = json.loads((root / "evaluation/public/localization_pilot_v2.json").read_bytes())
    assert len(manifest["cases"]) == 5
    assert not set(manifest["cases"]) & set(pilot["cases"])
    assert len(manifest["slots"]) == 30 and manifest["repeats"] == 3
    assert list(manifest["methods"]) == ["B2", "B2-ranked"]
    commands = json.loads(result.stdout)
    assert len(commands) == 5
    assert all(command[-2:] == ["--repeats", "3"] for command in commands[-2:])
