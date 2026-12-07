from math import isfinite
from statistics import median


_SECONDS = {"us": 1e-6, "ms": 1e-3, "s": 1}


def _seconds(record):
    value = record.content.get("duration")
    scale = _SECONDS.get(record.content.get("duration_unit")) if isinstance(record.content.get("duration_unit"), str) else None
    if scale and type(value) in (float, int) and isfinite(value) and value > 0:
        return value * scale
    return None


def _sample(parent, children):
    duration = _seconds(parent)
    if duration is None or parent.event_time is None:
        return None
    intervals = []
    for child in children:
        length = _seconds(child)
        if length is None or child.event_time is None:
            return None
        start = (child.event_time - parent.event_time).total_seconds()
        if start < 0 or start + length > duration + 1e-9:
            return None
        intervals.append((start, min(duration, start + length)))
    covered = end = 0
    for start, stop in sorted(intervals):
        covered += max(0, stop - max(start, end))
        end = max(end, stop)
    return duration - covered, covered


def _window_samples(results):
    if any(result.status != "ok" or result.truncated for result in results):
        return {}
    spans = {}
    for result in results:
        for span, ref in zip(result.records, result.evidence_ids, strict=True):
            key = span.content.get("trace_id"), span.content.get("span_id")
            if not all(isinstance(part, str) and part for part in key) or key in spans:
                return {}
            spans[key] = span, ref
    groups = {}
    for (trace, parent_id), (parent, ref) in spans.items():
        children = [(child, child_ref) for (t, _), (child, child_ref) in spans.items()
                    if t == trace and child.content.get("parent_span_id") == parent_id
                    and child.content.get("parent_service") == parent.entity and child.entity != parent.entity]
        if not children:
            continue
        sample = _sample(parent, [child for child, _ in children])
        if sample is None:
            return {}
        direction = parent.entity, children[0][0].entity
        groups.setdefault(direction, []).append((*sample, [ref, *(r for _, r in children)]))
    return groups


def trace_followup(before, after):
    """Choose a service to inspect from comparable observed parent/child durations."""
    base, incident = _window_samples(before), _window_samples(after)
    if len(base) != 1 or base.keys() != incident.keys():
        return None
    pair = next(iter(base))
    growth = [median(x[i] for x in incident[pair]) - median(x[i] for x in base[pair]) for i in range(2)]
    if max(growth) <= 0 or abs(growth[0] - growth[1]) < 1e-9:
        return None
    target = pair[int(growth[1] > growth[0])]
    refs = [ref for sample in base[pair] + incident[pair] for ref in sample[2]]
    return target, f"check {target}; caller residual / linked child growth (seconds): {growth}; evidence " + ", ".join(refs)
