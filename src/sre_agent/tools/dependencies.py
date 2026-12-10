from collections import defaultdict

from sre_agent.domain.models import SourceRecord, TimeWindow, ToolResult
from sre_agent.domain.models import Contract, Text


class DependencyQuery(Contract):
    service: Text


def get_dependencies(reader, context, service):
    window = TimeWindow(start=context.request.window_start, end=context.request.window_end)
    source = f"snapshot:{context.dataset_snapshot_id}:dependencies"
    case = reader.cases[context.dataset_snapshot_id]
    status = case["modalities"].get("traces", "unavailable")
    if status != "available":
        return ToolResult(status=status, source=source, query_window=window)
    path = reader.root / context.dataset_snapshot_id / "traces.jsonl"
    if not path.resolve().is_relative_to(reader.root):
        return ToolResult(status="rejected", source=source, error="snapshot outside configured root")
    deadline = reader.clock() + context.budget.tool_timeout_seconds
    spans = {}
    ambiguous = set()
    coverage = TimeWindow.model_validate(case["window"])
    try:
        index = reader.trace_indexes.get(context.dataset_snapshot_id)
        if index is not None:
            stream = index.related(service, window, context.allowed_services, deadline, reader.clock)
        else:
            stream = path.open(encoding="utf-8")
        try:
            for line in stream:
                if reader.clock() >= deadline:
                    return ToolResult(status="timeout", source=source, query_window=window)
                record = line if isinstance(line, SourceRecord) else SourceRecord.model_validate_json(line)
                if (record.entity not in context.allowed_services or record.event_time is None
                        or not record.applies_to(window) or not record.applies_to(coverage)):
                    continue
                key = record.content.get("trace_id"), record.content.get("span_id")
                if not all(isinstance(v, str) and v for v in key):
                    continue
                if key in spans:
                    ambiguous.add(key)
                spans[key] = record
        finally:
            stream.close()
    except TimeoutError:
        return ToolResult(status="timeout", source=source, query_window=window)
    except (OSError, ValueError, TypeError):
        return ToolResult(status="error", source=source, error="invalid trace observations")
    anchor = window.start + (window.end - window.start) / 2
    counts = defaultdict(lambda: [0, 0])
    refs = defaultdict(set)
    for key, child in spans.items():
        if reader.clock() >= deadline:
            return ToolResult(status="timeout",source=source,query_window=window)
        parent_key = child.content["trace_id"], child.content.get("parent_span_id")
        parent = spans.get(parent_key)
        if (key in ambiguous or parent_key in ambiguous or parent is None
                or parent.entity != service or child.entity == service
                or child.content.get("parent_service") != service or parent.event_time > child.event_time):
            continue
        # Keep each pair inside the same comparison window.
        if (parent.event_time >= anchor) != (child.event_time >= anchor):
            continue
        counts[child.entity][int(child.event_time >= anchor)] += 1
        if len(refs[child.entity]) < 12:
            refs[child.entity].update((parent.source_record_id, child.source_record_id))
    ordered = sorted(counts, key=lambda target: (-counts[target][1], target))
    if reader.clock() >= deadline:
        return ToolResult(status="timeout",source=source,query_window=window)
    records = tuple(SourceRecord(
        source_record_id=f"dependency:{service}:{target}", entity=target, validity=window,
        original_location="traces.jsonl",
        content={"caller": service, "callee": target, "before_count": counts[target][0],
                 "after_count": counts[target][1], "source_record_ids": sorted(refs[target]),
                 "duration_status": "not_compared"},
    ) for target in ordered[:context.budget.tool_record_limit])
    return ToolResult(status="ok" if records else "empty", source=source, query_window=window,
                      records=records, truncated=len(ordered) > len(records)
                      or "traces" in case.get("truncated_modalities", []),
                      source_sampled="traces" in case.get("truncated_modalities", []))
