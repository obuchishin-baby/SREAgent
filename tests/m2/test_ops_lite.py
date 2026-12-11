import json

import pytest
import importlib.util


@pytest.mark.parametrize("unit,ticks,expected", [
    ("us", 1700000000123456, "2023-11-14T22:13:20.123456+00:00"),
    ("ms", 1700000000123, "2023-11-14T22:13:20.123000+00:00"),
    ("s", 1700000000, "2023-11-14T22:13:20+00:00"),
])
def test_export_preserves_explicit_timestamp_units(tmp_path, unit, ticks, expected):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from sre_agent.evaluation.ops_lite import export_case
    source = tmp_path / "source"
    source.mkdir()
    (source / "label.json").write_text(json.dumps({"faults": [], "service_edges": [],
                                                   "process_applicable": False}))
    pq.write_table(pa.table({"time": pa.array([ticks], type=pa.timestamp(unit, tz="UTC")),
                            "service_name": ["front"], "message": ["request failed"]}),
                   source / "abnormal_logs.parquet")
    export_case(source, tmp_path / "out", "external-001")
    row = json.loads((tmp_path / "out/observations/external-001/logs.jsonl").read_text())
    assert row["event_time"] == expected
    assert row["content"]["phase"] == "abnormal"
    assert row["original_location"] == "abnormal_logs.parquet#row=0"
    manifest = json.loads((tmp_path / "out/observations/manifest.json").read_text())
    assert manifest["cases"][0]["window"]["start"] == ticks / {"us": 1e6, "ms": 1e3, "s": 1}[unit]


def test_export_keeps_answers_and_named_source_paths_outside_observations(tmp_path):
    assert importlib.util.find_spec("sre_agent.evaluation.ops_lite"), "offline export missing"
    from sre_agent.evaluation import ops_lite
    import pyarrow as pa
    import pyarrow.parquet as pq
    source = tmp_path/"secret-pod-failure"
    source.mkdir()
    for phase in ("normal","abnormal"):
        table = pa.table({"time":pa.array([1700000000000000000],type=pa.timestamp("ns",tz="UTC")),
                          "service_name":["db"],"trace_id":["t"],"span_id":["s"],
                          "parent_span_id":[""],"duration":[1],"span_name":["select"],
                          "attr.span_kind":["Server"]})
        pq.write_table(table, source/f"{phase}_traces.parquet")
        metrics = pa.table({"time":pa.array([1700000000000000000],type=pa.timestamp("ns",tz="UTC")),
                            "service_name":["db"], "metric":["cpu"], "value":[float("nan")]})
        pq.write_table(metrics,source/f"{phase}_metrics.parquet")
        hist = pa.table({"time":pa.array([1700000000000000000],type=pa.timestamp("ns",tz="UTC")),
                         "service_name":["db"],"metric":["request.duration"],"count":[10.0],"sum":[20.0]})
        pq.write_table(hist,source/f"{phase}_metrics_histogram.parquet")
    (source/"label.json").write_text(json.dumps({"faults":[{"service":"db","chaos_type":"PodFailure",
        "role":"required"}],"service_edges":[],"process_applicable":False}))
    out = tmp_path/"out"
    ops_lite.export_case(source,out,"external-001")
    assert (out/"answers/external-001.json").exists()
    text = (out/"observations/external-001/traces.jsonl").read_text()
    assert "secret-pod-failure" not in text and "PodFailure" not in text
    assert (out/"observations/manifest.json").exists()
    from sre_agent.tools.snapshots import SnapshotReader
    assert SnapshotReader(out/"observations").public_multimodal
    rows=[json.loads(x) for x in (out/"observations/external-001/metrics.jsonl").read_text().splitlines()]
    assert len(rows)==2 and rows[0]["content"]["count"]==10
    assert json.loads(text.splitlines()[0])["content"]["span_name"]=="select"


def test_process_score_requires_matching_cited_observation():
    assert importlib.util.find_spec("sre_agent.evaluation.ops_lite"), "process scoring missing"
    from sre_agent.evaluation import ops_lite
    assert callable(getattr(ops_lite, "score_diagnosis", None)), "process scoring missing"
    answer = {"root_services":["db"], "fault_types":["PodFailure"], "edges":[["db","front"]]}
    row = {"service":"db", "fault_type":"PodFailure",
           "edges":[{"source":"db","target":"front","evidence_ids":["r1"]}]}
    evidence = {"r1":{"source":"front","target":"db"}}
    assert ops_lite.score_diagnosis(answer,row,evidence)["edge_hits"] == 0
    evidence["r1"] = {"source":"db","target":"front","supports_propagation":True}
    assert ops_lite.score_diagnosis(answer,row,evidence)["edge_hits"] == 1
    assert ops_lite.score_diagnosis(answer,{},evidence)["service_hit"] is False


def test_export_links_parent_service_without_reading_label_during_conversion(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from sre_agent.evaluation.ops_lite import export_case
    source=tmp_path/"raw"
    source.mkdir()
    for phase in ("normal","abnormal"):
        pq.write_table(pa.table({
            "time":pa.array([1700000000000000000,1700000000000001000],type=pa.timestamp("ns",tz="UTC")),
            "service_name":["caller","callee"],"trace_id":["t","t"],"span_id":["p","c"],
            "parent_span_id":["","p"],"duration":[20,10],
        }),source/f"{phase}_traces.parquet")
    (source/"label.json").write_text(json.dumps({"faults":[],"service_edges":[],"process_applicable":False}))
    export_case(source,tmp_path/"bundle","external-001")
    rows=[json.loads(x) for x in (tmp_path/"bundle/observations/external-001/traces.jsonl").read_text().splitlines()]
    assert rows[1]["content"].get("parent_service")=="caller"
    assert rows[1]["content"]["phase"]=="normal"


def test_candidate_can_submit_cited_propagation_edges():
    from sre_agent.domain.models import Candidate
    payload=dict(root_cause_entity="callee",mechanism="PodFailure",granularity="mechanism",
                 status="insufficient_evidence",propagation_edges=[
                     {"source":"callee","target":"caller","evidence_ids":["ev-1","ev-2"]}])
    from pydantic import ValidationError
    try:
        candidate=Candidate.model_validate(payload)
    except ValidationError:
        pytest.fail("candidate schema cannot express propagation citations")
    assert candidate.propagation_edges[0].source=="callee"


def test_propagation_requires_linked_baseline_and_fault_evidence():
    from sre_agent.evaluation import ops_lite
    assert callable(getattr(ops_lite,"verify_edge",None)), "raw evidence verification missing"
    def span(service,phase,trace,span_id,parent="",error=False):
        return {"entity":service,"content":{"phase":phase,"trace_id":trace,"span_id":span_id,
                "parent_span_id":parent,"parent_service":"caller" if parent else None,
                "status_code":"Error" if error else "Unset","span_name":"op"}}
    records={"b1":span("caller","normal","b","p"),"b2":span("callee","normal","b","c","p"),
             "a1":span("caller","abnormal","a","p",error=True),
             "a2":span("callee","abnormal","a","c","p",error=True)}
    edge={"source":"callee","target":"caller","evidence_ids":list(records)}
    assert ops_lite.verify_edge(edge,records,list(records.values()))
    assert not ops_lite.verify_edge(dict(edge,source="caller",target="callee"),records,list(records.values()))
    assert not ops_lite.verify_edge(dict(edge,evidence_ids=["unknown"]),records,list(records.values()))
    # Citing only an error on the caller cannot establish a missing callee.
    assert not ops_lite.verify_edge(dict(edge,evidence_ids=["b1","b2","a1"]),records,list(records.values()))
    del records["a2"]
    assert ops_lite.verify_edge(dict(edge,evidence_ids=list(records)),records,list(records.values()))


def test_saved_run_score_keeps_failed_denominator_and_rejects_unknown_citations():
    from sre_agent.evaluation import ops_lite
    assert callable(getattr(ops_lite,"score_saved_run",None)), "saved-run scoring missing"
    answer={"root_services":["db"],"fault_types":["PodFailure"],"edges":[["db","front"]],
            "process_applicable":True}
    row={"status":"completed","raw_candidate":{"root_cause_entity":"db","mechanism":"PodFailure",
        "propagation_edges":[{"source":"db","target":"front","evidence_ids":["fake"]}]},
        "events":[{"next_check":{"name":"query_traces","arguments":{"service":"db"}},
                   "result":{"status":"empty","records":[]}}]}
    s=ops_lite.score_saved_run(answer,row,[])
    assert s["service_hit"] and s["type_hit"] and s["edge_hits"]==0
    assert not s["effective_inspection"]
    fail=ops_lite.score_saved_run(answer,{"status":"failed"},[])
    assert fail["expected_runs"]==1 and fail["failed"]==1 and not fail["service_hit"]
    assert ops_lite.score_saved_run(dict(answer,process_applicable=False),row,[])["edge_hits"] is None


def test_external_model_protocol_advertises_propagation():
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel
    try:
        config=DeepSeekConfig("test","secret",propagation=True)
    except TypeError:
        pytest.fail("external protocol opt-in missing")
    def transport(request,timeout):
        body=json.loads(request.data)
        assert "propagation_edges" in body["tools"][0]["function"]["parameters"]["properties"]
        return {"choices":[{"message":{"tool_calls":[{"type":"function","function":{"name":"submit_candidate",
                "arguments":json.dumps({"root_cause_entity":"db","status":"insufficient_evidence"})}}]}}]}
    result=DeepSeekModel(config,transport=transport).generate([],[],1000)
    assert result.output.root_cause_entity=="db"


def test_external_entry_plans_isolated_paired_batch():
    import subprocess,sys
    result=subprocess.run([sys.executable,"scripts/evaluate_ops_lite.py","--plan"],
                          capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    plan=json.loads(result.stdout)
    assert len(plan)==4
    assert plan[-1][-1]=="score"
    assert all("compose.evaluation.yaml" in " ".join(cmd) for cmd in plan)


def test_saved_score_resolves_timestamp_serialization_and_real_edge_refs():
    from sre_agent.evaluation.ops_lite import score_saved_run
    records=[]
    for phase,trace in (("normal","b"),("abnormal","a")):
        for service,span,parent in (("front","p",""),("db","c","p")):
            records.append({"source_record_id":f"{trace}:{span}","entity":service,
                "event_time":"2026-01-01T00:00:00Z","original_location":"traces.parquet",
                "content":{"phase":phase,"trace_id":trace,"span_id":span,"parent_span_id":parent,
                           "parent_service":"front" if parent else None,"span_name":"op",
                           "status_code":"Error" if phase=="abnormal" else "Unset"}})
    from copy import deepcopy
    returned=deepcopy(records)
    for r in returned:
        r["event_time"]="2026-01-01T00:00:00+00:00"
    ids=["ev"+str(i) for i in range(4)]
    row={"status":"completed","raw_candidate":{"root_cause_entity":"db",
         "propagation_edges":[{"source":"db","target":"front","evidence_ids":ids}]},
         "events":[{"result":{"evidence_ids":ids,"records":returned}}]}
    answer={"root_services":["db"],"fault_types":[],"edges":[["db","front"]],"process_applicable":True}
    assert score_saved_run(answer,row,records)["edge_hits"]==1


def test_offline_paired_batch_resumes_without_repeating_model_calls(tmp_path):
    from test_evidence_followup import trace_case
    from sre_agent.evaluation.ops_batch import run_batch
    from sre_agent.agent.scripted import ScriptedModel
    from sre_agent.domain.models import Candidate,BudgetConfig
    from sre_agent.domain.ports import GenerationResponse,TokenUsage
    reader=trace_case(tmp_path,90)
    manifest={"cases":["c"],"methods":["B2-followup","B2-dependency"],
              "slots":["c:B2-followup:1","c:B2-dependency:1"],"max_runs":2,"max_total_cost_usd":"1",
              "budget":BudgetConfig(input_tokens=24000).model_dump(),
              "price":{"input_per_million":".30","output_per_million":"1.20"},
              "prompt_version":"ops-lite-v1","alerts":{"c":"edge"},"alert":"Investigate errors"}
    r=GenerationResponse(output=Candidate(root_cause_entity="edge",granularity="entity",
        status="insufficient_evidence"),usage=TokenUsage(input_tokens=50,output_tokens=10))
    model=ScriptedModel([r]*4)
    first=run_batch(manifest,reader,tmp_path,model)
    assert first["finished"]==2 and first["failed"]==0
    remaining=model.remaining
    assert run_batch(manifest,reader,tmp_path,model)==first
    assert model.remaining==remaining


def test_external_context_requests_evidence_grounded_fault_and_path():
    from sre_agent.agent.context import build_context
    from sre_agent.domain.models import RunContext,RunInput
    c=RunContext(run_id="r",dataset_snapshot_id="external-001",software_version="ops-lite-v1",
        allowed_services={"front"},request=RunInput(alert="errors",alert_service="front",
        window_start=1700000000,window_end=1700000120))
    messages=build_context(c,"VERIFY",[],[],[],limit=24000)
    assert "propagation_edges" in messages[0]["content"]


def test_invalid_answer_never_publishes_observation_manifest(tmp_path):
    from sre_agent.evaluation.ops_lite import export_case
    source=tmp_path/"raw"
    source.mkdir()
    (source/"label.json").write_text("{}")
    import pyarrow as pa
    import pyarrow.parquet as pq
    pq.write_table(pa.table({"time":pa.array([1700000000000000000],type=pa.timestamp("ns",tz="UTC")),
                            "service_name":["db"],"trace_id":["t"],"span_id":["s"],"duration":[1]}),
                   source/"normal_traces.parquet")
    with pytest.raises((KeyError,ValueError)):
        export_case(source,tmp_path/"bundle","external-001")
    assert not (tmp_path/"bundle/observations/manifest.json").exists()


def test_external_boundary_rejects_extra_mount_and_hash_drift(tmp_path,monkeypatch):
    from sre_agent.evaluation.ops_batch import probe,hashes
    from types import SimpleNamespace
    import os
    (tmp_path/"observations").mkdir()
    (tmp_path/"results").mkdir()
    (tmp_path/"observations/manifest.json").write_text("{}")
    manifest={"observations_files":hashes(tmp_path/"observations")}
    monkeypatch.setattr(os,"statvfs",lambda p: SimpleNamespace(f_flag=1 if str(p).endswith("observations") else 0),
                        raising=False)
    monkeypatch.setattr(os,"ST_RDONLY",1,raising=False)
    assert probe("runner",manifest,tmp_path)["frozen_inputs_match"]
    (tmp_path/"observations/manifest.json").write_text('{"modified":true}')
    with pytest.raises(ValueError,match="input mismatch"):
        probe("runner",manifest,tmp_path)
    (tmp_path/"answers").mkdir()
    with pytest.raises(ValueError,match="mount"):
        probe("runner",manifest,tmp_path)


def test_external_entry_accepts_a_separate_frozen_batch(tmp_path):
    import subprocess
    import sys
    manifest = tmp_path / "flow.json"
    manifest.write_text("{}")
    result = subprocess.run([sys.executable, "scripts/evaluate_ops_lite.py", "--plan",
        "--manifest", str(manifest), "--bundle", str(tmp_path / "bundle"),
        "--output", str(tmp_path / "results")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    commands = json.loads(result.stdout)
    assert str(manifest.resolve()) + ":/app/ops-plan.json:ro" in commands[0]
