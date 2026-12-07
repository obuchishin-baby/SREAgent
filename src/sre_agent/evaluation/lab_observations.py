import json
from datetime import datetime, timedelta


def _walk_plan(plan):
    yield plan["Node Type"]
    for child in plan.get("Plans", []):
        yield from _walk_plan(child)


def export_lab(raw, output):
    experiment = json.loads(raw.read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=False)
    cases = []
    mapping = {}
    for number, phase in enumerate(experiment["lifecycle"] + experiment["index"], 1):
        case_id = f"local-lab-{number:03}"
        mapping[case_id] = phase["phase"]
        directory = output / case_id
        directory.mkdir()
        observations = {"metrics": [], "logs": [], "diagnostics": []}
        identifiers = {}

        def observe(modality, time, locator, content):
            observations[modality].append({
                "source_record_id": f"{case_id}-{modality}-{len(observations[modality]) + 1}",
                "entity": "database", "event_time": time, "content": content | {"pool_id": "lab-pool"},
                "original_location": f"{raw.name}#{locator}",
            })

        for position, event in enumerate(phase["events"], 1):
            locator = f"event={case_id}/{position}"
            when = event["time"]
            kind = event["event"]
            request = identifiers.setdefault(event["request_id"], f"r{len(identifiers) + 1}")
            fields = {"request_id": request}
            if "connection_id" in event:
                fields["connection_id"] = str(event["connection_id"])
                fields["backend_pid"] = event["backend_pid"]
            if kind in {"checkout", "request_end", "return", "pool_timeout"}:
                observe("logs", when, locator, fields | {"event": kind})
            if kind == "query_finished":
                observe("metrics", when, locator, fields | {
                    "signal": "query_latency_ms", "value": event["query_ms"], "query_id": "lab-lookup",
                })
            if kind == "request_end":
                observe("diagnostics", when, locator, fields | {"held_ms": event["held_ms"], "query_id": "lab-lookup"})
            if kind == "lease_observed":
                observe("diagnostics", when, locator,
                        fields | {"checked_out": True, "lifecycle_events_complete": event["lifecycle_events_complete"]})
        start = phase["start"]
        if "plan_observed_at" in phase:
            start = phase["plan_observed_at"]
            nodes = list(_walk_plan(phase["plan"][0]["Plan"]))
            observe("diagnostics", start, f"plan={case_id}", {
                "table": "lab_orders", "query_id": "lab-lookup", "matching_index": phase["index_present"],
                "plan_nodes": nodes, "access": "seq_scan" if "Seq Scan" in nodes else "indexed",
            })
        observe("metrics", phase["end"], f"pool={case_id}", {
            "signal": "pool_in_use", "value": phase["pool_after"]["checked_out"],
            "capacity": phase["pool_after"]["capacity"],
        })
        end = datetime.fromisoformat(phase["end"]) + timedelta(microseconds=1)
        for modality, rows in observations.items():
            with (directory / f"{modality}.jsonl").open("w", encoding="utf-8") as stream:
                for row in rows:
                    stream.write(json.dumps(row) + "\n")
        cases.append({"case_id": case_id, "allowed_services": ["checkout", "database"],
                      "window": {"start": start, "end": end.isoformat()},
                      "modalities": {modality: "available" for modality in observations}})
    manifest = {"source": "local-postgresql-fault-lab", "cases": cases}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return mapping
