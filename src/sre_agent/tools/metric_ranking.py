from collections import defaultdict
from math import ceil, isfinite
from statistics import median
import json

from sre_agent.domain.models import SourceRecord, TimeWindow, ToolResult
from .metric_series import compare_samples, metric_dimensions, metric_value


def tail_change(before, after):
    """Relative change in the nearest-rank 90th percentile of metric samples."""
    if min(len(before), len(after)) < 20:
        return None
    if any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in before + after):
        return None
    baseline = sorted(before)[ceil(.9 * len(before)) - 1]
    current = sorted(after)[ceil(.9 * len(after)) - 1]
    return (current - baseline) / baseline if baseline > 0 else None


def rank_metrics(reader, context, *, service_filter=None, semantics=True, prepare=False):
    """Compare observed medians on either side of the public alert anchor."""
    window = TimeWindow(start=context.request.window_start, end=context.request.window_end)
    anchor = window.start + (window.end - window.start) / 2
    case = reader.cases[context.dataset_snapshot_id]
    kind = "metric_details" if service_filter is not None else "metric_ranking"
    source = f"snapshot:{context.dataset_snapshot_id}:{kind}"

    def result(status, **fields):
        return ToolResult(status=status, query_window=window, source=source, **fields)

    availability = case["modalities"].get("metrics")
    if availability != "available":
        return result(availability if availability in {"timeout", "error"} else "unavailable")
    path = reader.root / context.dataset_snapshot_id / "metrics.jsonl"
    if not path.resolve().is_relative_to(reader.root):
        return result("rejected", error="snapshot outside configured root")
    samples = defaultdict(lambda: ([], []))
    source_ids = defaultdict(list)
    units = defaultdict(set)
    metadata = {}
    offsets = defaultdict(list)
    coverage = TimeWindow.model_validate(case["window"])
    deadline = reader.clock() + context.budget.tool_timeout_seconds
    cache_key = None
    if semantics:
        try:
            stamp = path.stat()
            cache_key = (context.dataset_snapshot_id, tuple(sorted(context.allowed_services)), window, stamp.st_size, stamp.st_mtime_ns)
        except OSError:
            return result("error", error="metric observations unavailable")
    cached = reader.metric_cache.get(cache_key) if semantics and not prepare else None
    if cached is not None:
        samples, source_ids, units, metadata = cached
    else:
        try:
            if path.stat().st_size > 256 * 1024 * 1024:
                return result("error", error="metric preparation resource limit")
            position = 0
            with path.open("rb") as stream:
                for line in stream:
                    line_offset = position
                    position += len(line)
                    if reader.clock() >= deadline:
                        return result("timeout")
                    record = SourceRecord.model_validate_json(line)
                    if (record.entity not in context.allowed_services or record.event_time is None
                            or (service_filter is not None and record.entity != service_filter)
                            or not record.applies_to(window) or not record.applies_to(coverage)):
                        continue
                    signal = record.content.get("signal")
                    dimensions = metric_dimensions(record.content) if semantics or prepare else {}
                    if prepare:
                        offsets[record.entity].append((record.event_time, line_offset, signal,
                                                       dimensions))
                    value = metric_value(record.content) if semantics else record.content.get("value")
                    if not isinstance(signal, str) or type(value) not in (int, float) or not isfinite(value):
                        continue
                    identity = json.dumps([dimensions, record.content.get("metric_type"),
                                           record.content.get("aggregation"), record.content.get("unit")], sort_keys=True) if semantics else ""
                    key = record.entity, signal, identity
                    phase = record.content.get("phase") if semantics else None
                    side = {"normal": 0, "abnormal": 1}.get(phase, int(record.event_time >= anchor))
                    samples[key][side].append((record.event_time, value) if semantics else value)
                    source_ids[key].append(record.source_record_id)
                    units[key].add(record.content.get("unit") or "unknown")
                    metadata[key] = {**record.content, "dimensions": dimensions}
        except (OSError, ValueError, TypeError):
            return result("error", error="invalid metric observations")
        if prepare and service_filter is None:
            reader.metric_cache.clear()
            reader.metric_cache[cache_key] = (samples, source_ids, units, metadata)
            reader.metric_offsets.clear()
            reader.metric_offsets[cache_key] = offsets

    ordered = []
    for key, windows in samples.items():
        service, signal, identity = key
        if service_filter is not None and service != service_filter:
            continue
        extra = {}
        if semantics:
            windows, extra = compare_samples(windows, metadata[key])
            extra["dimensions"] = metadata[key]["dimensions"]
        before, after = windows
        insufficient = semantics and metadata[key].get("metric_type") == "counter" and (not before or not after)
        if (not after and not insufficient) or signal == "latency-50":
            continue
        baseline = median(before) if before else None
        current = median(after) if after else None
        if current == baseline and service_filter is None:
            continue
        # Cross-metric changes are comparable only with a nonzero baseline.
        change = abs(current - baseline) / abs(baseline) if baseline and current is not None else None
        if insufficient or extra.get("semantic_status") == "unknown_temporality":
            change = None
        known_units = units[key]
        content = {"signal": signal, "before": baseline, "after": current,
                   "before_count": len(before), "after_count": len(after),
                   "unit": next(iter(known_units)) if len(known_units) == 1 else "unknown",
                   "relative_change": change, "source_record_ids": source_ids[key], **extra}
        if service_filter is not None:
            status = ("insufficient_samples" if insufficient else "missing_baseline" if baseline is None else "unchanged" if current == baseline
                      else "rose_from_zero" if baseline == 0 and current > 0 else "changed")
            content["change_status"] = status
        ordered.append((-(change or 0), service, signal, identity, content))
    if service_filter is not None:
        priority = {"rose_from_zero": 0, "changed": 1, "missing_baseline": 2, "unchanged": 3}
        priority["insufficient_samples"] = 4
        details = sorted(ordered, key=lambda item: (priority[item[4]["change_status"]], *item[:4]))
        records = tuple(SourceRecord(source_record_id=f"detail:{service}:{signal}:{identity}", entity=service,
                                     validity=window, original_location="metrics.jsonl", content=content)
                        for _, service, signal, identity, content in details[:context.budget.tool_record_limit])
        return result("ok" if records else "empty", records=records,
                      truncated=len(records) < len(details) or "metrics" in case.get("truncated_modalities", []),
                      source_sampled="metrics" in case.get("truncated_modalities", []))
    selected = {}
    related = defaultdict(list)
    for _, service, signal, identity, content in sorted(ordered):
        if service not in selected:
            selected[service] = SourceRecord(
                source_record_id=f"median:{service}:{signal}", entity=service, validity=window,
                original_location="metrics.jsonl", content=content)
        elif len(related[service]) < 3:
            related[service].append(signal)
    keep = min(3, context.budget.tool_record_limit)
    records = tuple(record.model_copy(update={"content": record.content | {"other_changes": related[service]}})
                    for service, record in list(selected.items())[:keep])
    return result("ok" if records else "empty", records=records,
                  truncated=len(selected) > keep or "metrics" in case.get("truncated_modalities", []),
                  source_sampled="metrics" in case.get("truncated_modalities", []))
