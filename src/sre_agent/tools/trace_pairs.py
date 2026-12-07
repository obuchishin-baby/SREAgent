from collections import Counter

from sre_agent.domain.models import TimeWindow, ToolResult
from .traces import redact_parent


def inspect_trace_changes(reader, context, service):
    window = TimeWindow(start=context.request.window_start, end=context.request.window_end)
    source = f"snapshot:{context.dataset_snapshot_id}:traces"
    index = reader.trace_indexes.get(context.dataset_snapshot_id)
    if index is None:
        return ToolResult(status="unavailable", source=source, query_window=window,
                          error="trace index was not prepared")
    deadline = reader.clock() + context.budget.tool_timeout_seconds
    coverage = TimeWindow.model_validate(reader.cases[context.dataset_snapshot_id]["window"])
    try:
        records = [r for r in index.related(service, window, context.allowed_services, deadline, reader.clock)
                   if r.applies_to(coverage)]
        counts = Counter((r.content.get("trace_id"), r.content.get("span_id")) for r in records)
        spans = {(r.content.get("trace_id"), r.content.get("span_id")): r for r in records}
        midpoint = window.start + (window.end - window.start) / 2
        pairs = {}
        for child in records:
            if reader.clock() >= deadline:
                raise TimeoutError
            content = child.content
            key = content.get("trace_id"), content.get("span_id")
            parent_key = content.get("trace_id"), content.get("parent_span_id")
            parent = spans.get(parent_key)
            if (not all(key) or parent is None or counts[key] != 1 or counts[parent_key] != 1
                    or parent.entity != service or child.entity == service
                    or content.get("parent_service") != service or parent.event_time > child.event_time
                    or (parent.event_time >= midpoint) != (child.event_time >= midpoint)):
                continue
            side = int(child.event_time >= midpoint)
            group = child.entity, parent.content.get("span_name"), content.get("span_name"), side
            previous = pairs.get(group)
            priority = str(content.get("status_code")).lower() in {"error", "2"}
            if previous is None or priority:
                pairs[group] = (parent, child)
        selected = {}
        # Interleave both windows for each operation and dependency.
        for key in sorted(pairs, key=str):
            for record in pairs[key]:
                if record.source_record_id not in selected and len(selected) < context.budget.tool_record_limit:
                    selected[record.source_record_id] = redact_parent(record, context.allowed_services)
        for record in records:
            if record.source_record_id not in selected and len(selected) < context.budget.tool_record_limit:
                selected[record.source_record_id] = redact_parent(record, context.allowed_services)
        return ToolResult(status="ok" if selected else "empty", source=source, query_window=window,
                          records=tuple(selected.values()), truncated=len(selected) < len(records)
                          or "traces" in reader.cases[context.dataset_snapshot_id].get("truncated_modalities", []))
    except TimeoutError:
        return ToolResult(status="timeout", source=source, query_window=window)
    except (OSError, ValueError, TypeError):
        return ToolResult(status="error", source=source, query_window=window,
                          error="trace comparison failed")
