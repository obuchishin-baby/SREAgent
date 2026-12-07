import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sre_agent.domain.models import TimeWindow


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
SOURCE = "rcaeval-public-development"
TEST_SOURCE = "rcaeval-public-test"
SOURCES = {"metrics": "metrics.parquet", "logs": "logs.parquet", "traces": "traces.parquet"}
ANSWER_VALUE = re.compile(
    r"(?i)\b(?:re2ob_[a-z0-9-]+_[a-z0-9-]+_\d+|[a-z0-9-]+_(?:cpu|mem|disk|delay|loss|socket)[/\\]\d+)(?![\w])"
)
ANSWER_FIELD = re.compile(
    r'''(?i)(?<![\w-])["']?(?:root[_ -]?cause(?:[_ -]?(?:service|indicator|entity))?|'''
    r'''ground[_ -]?truth|inject[_ -]?time|answer(?:[_ -]?(?:key|label))?)["']?\s*[:=]\s*'''
    r'''(?:"[^"]*"|'[^']*'|[^\s,;}]+)'''
)
SECRET_FIELDS = re.compile(
    r'''(?i)\b(password|passwd|token|api[_-]?key|authorization)\s*[:=]\s*(?:"[^"]*"|'[^']*'|(?:bearer\s+)?[^\s,;]+)''',
)


def parquet_rows(path):
    import pyarrow.parquet as parquet

    for batch in parquet.ParquetFile(path).iter_batches(batch_size=8192):
        yield from batch.to_pylist()


def stamp(value, *, milliseconds=False):
    if type(value) is not int:
        raise ValueError("RCAEval timestamps must be integer Unix time")
    return EPOCH + (timedelta(milliseconds=value) if milliseconds else timedelta(seconds=value))


def record(modality, index, service, when, content, *, column=None):
    suffix = f"&column={column}" if column else ""
    return {
        "source_record_id": f"{modality}:{index}{suffix}",
        "entity": service, "event_time": when.isoformat(), "content": content,
        "original_location": f"{SOURCES[modality]}#row={index}{suffix}",
    }


def metric_records(rows, window, services):
    for index, row in enumerate(rows):
        when = stamp(row["time"])
        if not window.start <= when < window.end:
            continue
        for column, value in row.items():
            service, separator, signal = column.partition("_")
            if separator and service in services and type(value) in (int, float) and math.isfinite(value):
                yield record("metrics", index, service, when, {"signal": signal, "value": value}, column=column)


def log_records(rows, window, services, *, blind=False):
    for index, row in enumerate(rows):
        service, when = row["container_name"], stamp(row["timestamp"])
        if service not in services or not window.start <= when < window.end:
            continue
        message = row["message"]
        safe = SECRET_FIELDS.sub(r"\1=[redacted]", message) if isinstance(message, str) else ""
        if blind:
            safe = ANSWER_VALUE.sub("[redacted]", ANSWER_FIELD.sub("[redacted]", safe))
        yield record("logs", index, service, when, {
            "message": safe[:1024], "message_truncated": len(safe) > 1024,
        })


def trace_records(rows, window, services):
    spans = []
    entities = {}
    ambiguous = set()
    for index, row in enumerate(rows):
        when = stamp(row["startTimeMillis"], milliseconds=True)
        if row["serviceName"] not in services or not window.start <= when < window.end:
            continue
        key = row["traceID"], row["spanID"]
        if any(not isinstance(part, str) or not part for part in key):
            continue
        if key in entities and entities[key] != row["serviceName"]:
            ambiguous.add(key)
        entities[key] = row["serviceName"]
        spans.append((index, row, when))
    for index, row, when in spans:
        content = {"trace_id": row["traceID"], "span_id": row["spanID"],
                   "duration": row.get("duration"), "status_code": row.get("statusCode")}
        if parent := row.get("parentSpanID"):
            key = row["traceID"], parent
            if key in entities and key not in ambiguous:
                content.update(parent_span_id=parent, parent_service=entities[key])
            else:
                content["parent_redacted"] = True
        yield record("traces", index, row["serviceName"], when, content)


def export_case(raw: Path, observations: Path, case_id: str, window: TimeWindow,
                allowed_services, *, rows=parquet_rows):
    match = re.fullmatch(r"public-(dev|test)-\d{3}", case_id)
    if match is None:
        raise ValueError("expected an anonymous public case ID")
    split = match[1]
    source_id = TEST_SOURCE if split == "test" else SOURCE
    services = frozenset(allowed_services)
    if not services:
        raise ValueError("at least one authorized service is required")
    manifest = observations / "manifest.json"
    index = (json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file()
             else {"source": source_id, "split": split, "cases": []})
    if index["source"] != source_id or index["split"] != split or any(case["case_id"] == case_id for case in index["cases"]):
        raise ValueError("output is incompatible or case ID already exists")
    directory = observations / case_id
    directory.mkdir(parents=True, exist_ok=False)
    availability = {"diagnostics": "unavailable", "topology": "unavailable"}
    counts = {}
    for modality, convert in (("metrics", metric_records), ("logs", log_records), ("traces", trace_records)):
        source = raw / SOURCES[modality]
        availability[modality] = "available" if source.is_file() else "unavailable"
        if availability[modality] == "available":
            counts[modality] = 0
            with (directory / f"{modality}.jsonl").open("w", encoding="utf-8") as output:
                options = {"blind": split == "test"} if modality == "logs" else {}
                for item in convert(rows(source), window, services, **options):
                    output.write(json.dumps(item, ensure_ascii=False, allow_nan=False) + "\n")
                    counts[modality] += 1
    index["cases"].append({"case_id": case_id, "window": window.model_dump(mode="json"),
                           "allowed_services": sorted(services), "modalities": availability})
    staged = manifest.with_suffix(".tmp")
    staged.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    staged.replace(manifest)
    return counts
