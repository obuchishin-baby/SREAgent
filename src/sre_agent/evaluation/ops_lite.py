import json
from math import isfinite
from datetime import datetime, timezone
from pathlib import Path
from itertools import product
from collections import defaultdict
from sre_agent.domain.models import SourceRecord


def export_case(source, destination, case_id):
    """Export telemetry under an anonymous ID; keep answer files in a separate root."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    if not case_id.startswith("external-") or not case_id.removeprefix("external-").isdigit():
        raise ValueError("anonymous external case ID required")
    label = json.loads((source/"label.json").read_bytes())
    required = [f for f in label["faults"] if f["role"]=="required"]
    answer = {"root_services":[f["service"] for f in required],
              "fault_types":[f["chaos_type"] for f in required],
              "edges":label["service_edges"],"process_applicable":label["process_applicable"]}
    destination = Path(destination)
    output = destination / "observations" / case_id
    output.mkdir(parents=True, exist_ok=False)
    services, timestamps = set(), []
    modalities = {}
    for modality in ("traces", "metrics", "logs"):
        records = []
        families = ("metrics","metrics_histogram","metrics_sum") if modality == "metrics" else (modality,)
        for phase, family in product(("normal", "abnormal"), families):
            path = source / f"{phase}_{family}.parquet"
            if not path.exists():
                continue
            table = pq.read_table(path)
            time_column = table.schema.get_field_index("time")
            field = table.schema.field(time_column)
            if not pa.types.is_timestamp(field.type):
                raise ValueError("expected typed timestamps with an explicit unit")
            # Fixed ops-lite sources include microsecond log timestamps. Normalize
            # typed instants before reading integers; never guess a numeric unit.
            normalized = table["time"].cast(pa.timestamp("ns", tz=field.type.tz))
            table = table.set_column(time_column, "time", normalized.cast(pa.int64()))
            rows = table.to_pylist()
            parents = defaultdict(list)
            if modality == "traces":
                for row in rows:
                    parents[row.get("trace_id"),row.get("span_id")].append(row.get("service_name"))
            for index, row in enumerate(rows):
                service = row.get("service_name")
                if not isinstance(service, str) or not service:
                    continue
                timestamp = row["time"]
                seconds, ns = divmod(timestamp, 1_000_000_000)
                when = datetime.fromtimestamp(seconds, timezone.utc).replace(microsecond=ns//1000).isoformat()
                services.add(service)
                timestamps.append(timestamp)
                if modality == "metrics":
                    if family == "metrics_histogram":
                        content = {"signal":row["metric"], "aggregation":"histogram",
                                   **{k:v for k,v in row.items() if k in {"count","sum","min","max"}
                                      and type(v) in (int,float) and isfinite(v)}}
                    else:
                        if type(row["value"]) not in (int,float) or not isfinite(row["value"]):
                            continue
                        content = {"signal":row["metric"], "value":row["value"], "aggregation":family}
                    content.update({key: row[key] for key in ("metric_type", "unit", "temporality", "is_monotonic", "interval_seconds")
                                    if row.get(key) is not None})
                    content["dimensions"] = {key: value for key, value in row.items()
                                             if key.startswith("attr.") and value is not None}
                elif modality == "logs":
                    content = {"message":row.get("message") or "", "trace_id":row.get("trace_id")}
                else:
                    content = {k:row.get(k) for k in ("trace_id","span_id","parent_span_id","duration","span_name")}
                    content["span_kind"] = row.get("attr.span_kind")
                    content["status_code"] = row.get("attr.status_code")
                    parent = parents.get((row.get("trace_id"),row.get("parent_span_id")),[])
                    if len(parent)==1 and isinstance(parent[0],str):
                        content["parent_service"]=parent[0]
                content["phase"]=phase
                records.append({"source_record_id":f"{phase}:{family}:{index}", "entity":service,
                                "event_time":when,"content":content,
                                "original_location":f"{phase}_{family}.parquet#row={index}"})
        modalities[modality] = "available" if records else "unavailable"
        (output/f"{modality}.jsonl").write_text("".join(json.dumps(r,allow_nan=False)+"\n" for r in records),
                                               encoding="utf-8")
    if not timestamps:
        raise ValueError("empty telemetry")
    # Match the microsecond precision of the exported ISO timestamps. Floating
    # division of large nanosecond integers can otherwise exclude the first row.
    window = {"start":(min(timestamps)//1000)/1_000_000,
              "end":(max(timestamps)//1000)/1_000_000+0.001}
    manifest_path = output.parent/"manifest.json"
    manifest = json.loads(manifest_path.read_bytes()) if manifest_path.exists() else {
        "source":"ops-lite-telemetry-v1","cases":[]}
    manifest["cases"].append({"case_id":case_id,"allowed_services":sorted(services),
                              "window":window,"modalities":modalities})
    manifest_path.write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    answers = destination/"answers"
    answers.mkdir(exist_ok=True)
    (answers/f"{case_id}.json").write_text(json.dumps(answer,indent=2),encoding="utf-8")


def score_diagnosis(answer, diagnosis, verified_evidence):
    """Score against separately reviewed, direction-specific propagation evidence."""
    proposed = diagnosis.get("edges", [])
    supported = set()
    for edge in proposed:
        direction = edge.get("source"), edge.get("target")
        for ref in edge.get("evidence_ids", []):
            evidence = verified_evidence.get(ref, {})
            if (evidence.get("source"), evidence.get("target")) == direction and evidence.get("supports_propagation") is True:
                supported.add(direction)
    expected = {tuple(e) for e in answer["edges"]}
    return {"service_hit":diagnosis.get("service") in answer["root_services"],
            "type_hit":diagnosis.get("fault_type") in answer["fault_types"],
            "edge_hits":len(expected & supported) if answer.get("process_applicable", True) else None}


def verify_edge(edge, evidence, complete_traces):
    """Check a cited callee-to-caller error path against baseline and incident spans."""
    refs=edge.get("evidence_ids",[])
    if not refs or any(ref not in evidence for ref in refs):
        return False
    cited=[evidence[ref] for ref in refs]
    source,target=edge["source"],edge["target"]
    def linked(parent,child):
        p,c=parent["content"],child["content"]
        return (parent["entity"]==target and child["entity"]==source
                and bool(p.get("trace_id")) and p.get("trace_id")==c.get("trace_id")
                and bool(p.get("span_id")) and p.get("span_id")==c.get("parent_span_id")
                and c.get("parent_service")==target)
    def error(record):
        return str(record["content"].get("status_code")).lower() in {"error","2"}
    normal=[r for r in cited if r["content"].get("phase")=="normal"]
    incident=[r for r in cited if r["content"].get("phase")=="abnormal"]
    baseline=[(p,c) for p in normal for c in normal if linked(p,c) and not error(p) and not error(c)]
    for parent,child in baseline:
        operation=parent["content"].get("span_name")
        if not operation:
            continue
        affected=[r for r in incident if r["entity"]==target and error(r)
                  and r["content"].get("span_name")==operation]
        if any(linked(p,c) and error(c) for p in affected for c in incident):
            return True
        # Absence requires the complete exported incident scope, not just cited samples.
        if affected and not any(r["entity"]==source and r["content"].get("phase")=="abnormal"
                                for r in complete_traces):
            return True
    return False


def score_saved_run(answer,row,complete_traces, *, publication=False):
    candidate=(row.get("raw_candidate") or {}) if row["status"]=="completed" else {}
    full={r["source_record_id"]:SourceRecord.model_validate(r) for r in complete_traces}
    evidence={}
    inspected=set()
    for event in row.get("events",[]):
        action,result=event.get("next_check") or {},event.get("result") or {}
        records=result.get("records",[])
        target=action.get("arguments",{}).get("service")
        if action.get("name") in {"query_traces","query_metrics","search_logs"} and result.get("status")=="ok":
            if any(r["entity"]==target for r in records):
                inspected.add(target)
        for ref,record in zip(result.get("evidence_ids",[]),records):
            if full.get(record["source_record_id"])==SourceRecord.model_validate(record):
                evidence[ref]=record
    edges=candidate.get("propagation_edges",[])
    supported={ (e["source"],e["target"]) for e in edges if verify_edge(e,evidence,complete_traces) }
    expected={tuple(e) for e in answer["edges"]}
    applicable=answer.get("process_applicable",False)
    score = {
        "expected_runs":1,"failed":int(row["status"]!="completed"),
        "service_hit":candidate.get("root_cause_entity") in answer["root_services"],
        "type_hit":candidate.get("mechanism") in answer["fault_types"],
        "effective_inspection":bool(set(answer["root_services"]) & inspected),
        "edge_hits":len(expected & supported) if applicable else None,
        "expected_edges":len(expected) if applicable else None,
        "submitted_edges":len({(e["source"],e["target"]) for e in edges}),
        "supported_edges":len(supported),
        "published":(row.get("report") or {}).get("status")=="supported",
    }
    if publication:
        findings = [finding for finding in (row.get("report") or {}).get("findings", [])
                    if finding.get("status") == "supported"]
        published_edges = [edge for finding in findings for edge in finding.get("propagation_edges", [])]
        verified = {(edge["source"], edge["target"]) for edge in published_edges
                    if verify_edge(edge, evidence, complete_traces)}
        score.update(
            type_hit=score["type_hit"] if answer["fault_types"] else None,
            published_service_hit=any(f["root_cause_entity"] in answer["root_services"] for f in findings),
            published_type_hit=any(f.get("mechanism") in answer["fault_types"] for f in findings)
                               if answer["fault_types"] else None,
            published_edge_hits=len(expected & verified) if applicable else None,
            published_supported_edges=len(verified),
        )
    return score
