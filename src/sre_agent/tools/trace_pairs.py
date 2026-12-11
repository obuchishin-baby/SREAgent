from collections import Counter
from typing import Literal, Self

from pydantic import model_validator

from sre_agent.domain.models import Contract, Coverage, Text, TimeWindow, ToolResult, UtcDatetime
from .traces import redact_parent


MAX_RECORD_BYTES = 8_192
MAX_RECORD_PAYLOAD_BYTES = 24_576


class TracePairQuery(Contract):
    caller: Text
    callee: Text
    operation: Text | None = None
    phase: Literal["both", "normal", "incident"] = "both"
    window_start: UtcDatetime
    window_end: UtcDatetime

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.window_end <= self.window_start:
            raise ValueError("window_end must be after window_start")
        return self

    def window(self) -> TimeWindow:
        return TimeWindow(start=self.window_start, end=self.window_end)


def inspect_trace_changes(reader, context, service, *, callee=None, operation=None,
                          phase="both", scope=None, strict_pairs=False):
    window = scope or TimeWindow(start=context.request.window_start, end=context.request.window_end)
    source = f"snapshot:{context.dataset_snapshot_id}:traces"
    index = reader.trace_indexes.get(context.dataset_snapshot_id)
    if index is None:
        return ToolResult(status="unavailable", source=source, query_window=window,
                          error="trace index was not prepared")
    deadline = reader.clock() + context.budget.tool_timeout_seconds
    coverage = TimeWindow.model_validate(reader.cases[context.dataset_snapshot_id]["window"])
    try:
        midpoint = context.request.window_start + (context.request.window_end - context.request.window_start) / 2
        records = [r for r in index.related(service, window, context.allowed_services, deadline, reader.clock)
                   if r.applies_to(coverage) and (phase == "both" or
                   (r.event_time < midpoint if phase == "normal" else r.event_time >= midpoint))]
        counts = Counter((r.content.get("trace_id"), r.content.get("span_id")) for r in records)
        spans = {(r.content.get("trace_id"), r.content.get("span_id")): r for r in records}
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
                    or (callee is not None and child.entity != callee)
                    or (operation is not None and parent.content.get("span_name") != operation)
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
        omission = None
        if strict_pairs:
            grouped = {}
            for (peer, caller_op, callee_op, side), pair in pairs.items():
                grouped.setdefault((peer, caller_op, callee_op), {})[side] = pair
            consumed_bytes = 0

            def add_unit(unit):
                nonlocal consumed_bytes
                additions = {}
                for record in unit:
                    if record.source_record_id not in selected:
                        additions[record.source_record_id] = redact_parent(record, context.allowed_services)
                sizes = [len(record.model_dump_json().encode("utf-8")) + 1
                         for record in additions.values()]
                if any(size > MAX_RECORD_BYTES for size in sizes):
                    return "record exceeds byte limit"
                if (len(selected) + len(additions) > context.budget.tool_record_limit
                        or consumed_bytes + sum(sizes) > MAX_RECORD_PAYLOAD_BYTES):
                    return "group exceeds record or payload limit"
                selected.update(additions)
                consumed_bytes += sum(sizes)
                return None

            ordered_groups = sorted(grouped.items(), key=lambda item: str(item[0]))
            if phase == "both":
                # Visit every complete group before considering any partial group.
                for group_key, phases in ordered_groups:
                    if 0 in phases and 1 in phases:
                        reason = add_unit((*phases[0], *phases[1]))
                        if reason is not None:
                            omission = (f"{reason}; query operation={group_key[1]} "
                                        "with a narrower phase/window")
                    else:
                        missing = "incident" if 1 not in phases else "normal"
                        omission = f"partial trace group; {missing} pair was not observed"
            if not selected:
                # No complete group fits. Return whole linked pairs with explicit gaps.
                for group_key, phases in ordered_groups:
                    for side in sorted(phases):
                        reason = add_unit(phases[side])
                        if reason is not None:
                            omission = (f"{reason}; query operation={group_key[1]} "
                                        f"phase={('normal', 'incident')[side]}")
                        elif phase == "both" and len(phases) == 2:
                            other = 1 - side
                            if not all(record.source_record_id in selected for record in phases[other]):
                                omission = (f"partial trace group; query operation={group_key[1]} "
                                            f"phase={('normal', 'incident')[other]} for the omitted pair")
        else:
            # Preserve the legacy inspection result and its pre-existing selection order.
            for key in sorted(pairs, key=str):
                for record in pairs[key]:
                    if record.source_record_id not in selected and len(selected) < context.budget.tool_record_limit:
                        selected[record.source_record_id] = redact_parent(record, context.allowed_services)
            for record in records:
                if record.source_record_id not in selected and len(selected) < context.budget.tool_record_limit:
                    selected[record.source_record_id] = redact_parent(record, context.allowed_services)
        covered_start, covered_end = max(window.start, coverage.start), min(window.end, coverage.end)
        covered = TimeWindow(start=covered_start, end=covered_end) if covered_start < covered_end else None
        return ToolResult(status="ok" if selected else "empty", source=source, query_window=window,
                          records=tuple(selected.values()), error=omission,
                          truncated=bool(omission) or len(selected) < len(records)
                          or "traces" in reader.cases[context.dataset_snapshot_id].get("truncated_modalities", []),
                          source_sampled="traces" in reader.cases[context.dataset_snapshot_id].get("truncated_modalities", []),
                          coverage=Coverage(observed=len(records), window=covered) if strict_pairs and covered else None)
    except TimeoutError:
        return ToolResult(status="timeout", source=source, query_window=window)
    except (OSError, ValueError, TypeError):
        return ToolResult(status="error", source=source, query_window=window,
                          error="trace comparison failed")
