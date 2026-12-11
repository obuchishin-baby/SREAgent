"""Assemble linked trace witnesses from already acquired, readable raw evidence."""

from collections import defaultdict
from dataclasses import dataclass

from sre_agent.domain.models import SourceRecord


ROLES = ("normal_parent", "normal_child", "incident_parent", "incident_child")


@dataclass(frozen=True)
class TraceEvidenceGroup:
    caller: str
    callee: str
    caller_operation: str
    callee_operation: str
    roles: dict[str, tuple[str, ...]]
    receipt_ids: dict[str, tuple[str, ...]]
    complete: bool
    gaps: tuple[str, ...]


@dataclass(frozen=True)
class TraceGroupAssembly:
    groups: tuple[TraceEvidenceGroup, ...]
    unmatched_refs: tuple[str, ...]
    ambiguous_refs: tuple[str, ...]


def explicit_trace_phase(record):
    value = record.content.get("phase")
    if isinstance(value, str):
        if value.lower() in {"normal", "baseline", "healthy"}:
            return "normal"
        if value.lower() in {"incident", "abnormal", "fault"}:
            return "incident"
    return None


def assemble_trace_groups(context, ledger, results, *, caller: str, callee: str,
                          explicit_phases=False) -> TraceGroupAssembly:
    if caller not in context.allowed_services or callee not in context.allowed_services:
        raise ValueError("trace group endpoint outside authorized scope")
    midpoint = context.request.window_start + (context.request.window_end - context.request.window_start) / 2
    def phase_of(record):
        return explicit_trace_phase(record) if explicit_phases else (
            "normal" if record.event_time < midpoint else "incident")
    records = {}
    for result in results:
        if not result.source.endswith(":traces") or len(result.evidence_ids) != len(result.records):
            continue
        for ref, raw in zip(result.evidence_ids, result.records, strict=True):
            evidence = ledger.read(context, ref)
            if (evidence is not None and evidence.source == result.source and evidence.event_time is not None
                    and evidence.model_dump(include=set(SourceRecord.model_fields)) == raw.model_dump()):
                records[ref] = evidence

    def ordered(refs):
        return tuple(sorted(set(refs), key=lambda ref: (records[ref].source_record_id, ref)))

    spans = defaultdict(list)
    for ref, record in records.items():
        trace, span = record.content.get("trace_id"), record.content.get("span_id")
        if isinstance(trace, str) and trace and isinstance(span, str) and span:
            spans[trace, span].append(ref)
    ambiguous = {ref for refs in spans.values() if len(refs) > 1 for ref in refs}
    pairs = defaultdict(lambda: {"normal": [], "incident": []})
    matched = set()
    for child_ref, child in records.items():
        if child.entity != callee or child_ref in ambiguous:
            continue
        trace = child.content.get("trace_id")
        parent_span = child.content.get("parent_span_id")
        if not isinstance(trace, str) or not isinstance(parent_span, str):
            continue
        parent_refs = spans.get((trace, parent_span), ())
        if len(parent_refs) != 1:
            continue
        parent_ref = parent_refs[0]
        parent = records[parent_ref]
        if (parent.entity != caller or parent_ref in ambiguous
                or child.content.get("parent_service") != caller
                or parent.event_time > child.event_time
                or phase_of(parent) is None or phase_of(parent) != phase_of(child)):
            continue
        caller_op, callee_op = parent.content.get("span_name"), child.content.get("span_name")
        if not isinstance(caller_op, str) or not caller_op or not isinstance(callee_op, str) or not callee_op:
            continue
        phase = phase_of(parent)
        pairs[caller_op, callee_op][phase].append((parent_ref, child_ref))
        matched.update((parent_ref, child_ref))

    groups = []
    for (caller_op, callee_op), phases in sorted(pairs.items()):
        roles = {}
        for phase in ("normal", "incident"):
            pair_refs = phases[phase]
            parent_refs = [parent for parent, _ in pair_refs]
            child_refs = [child for _, child in pair_refs]
            if not pair_refs:
                parent_refs = [ref for ref, record in records.items()
                    if record.entity == caller and record.content.get("span_name") == caller_op
                    and phase_of(record) == phase]
                child_refs = [ref for ref, record in records.items()
                    if record.entity == callee and record.content.get("span_name") == callee_op
                    and record.content.get("parent_service") == caller
                    and phase_of(record) == phase]
            roles[f"{phase}_parent"] = ordered(parent_refs)
            roles[f"{phase}_child"] = ordered(child_refs)
        gaps = tuple(f"{phase}_pair_missing" for phase in ("normal", "incident") if not phases[phase])
        receipt_ids = {ref: tuple(receipt.receipt_id for receipt in ledger.receipts_for(context, ref))
                       for role in ROLES for ref in roles[role]}
        groups.append(TraceEvidenceGroup(caller, callee, caller_op, callee_op,
                                         roles, receipt_ids, not gaps, gaps))
    return TraceGroupAssembly(tuple(groups), ordered(set(records) - matched), ordered(ambiguous))
