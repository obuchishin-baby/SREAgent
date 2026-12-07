from dataclasses import dataclass
from datetime import datetime
from itertools import product
from math import isfinite

from sre_agent.domain.models import Candidate, Evidence, PropagationEdge, RunContext, TimeWindow, ToolResult, ToolStatus
from sre_agent.storage.evidence import EvidenceLedger


@dataclass(frozen=True)
class CheckResult:
    passed: bool | None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ValidationResult:
    hard: CheckResult
    semantic: CheckResult
    mechanism: CheckResult
    supporting_evidence_ids: tuple[str, ...]
    counter_evidence_ids: tuple[str, ...]
    rationale: str | None = None
    connection_id: str | None = None
    propagation_edges: tuple[PropagationEdge, ...] = ()


@dataclass(frozen=True)
class _Chain:
    records: tuple[Evidence, ...]
    connection_id: str
    rationale: str
    counters: tuple[Evidence, ...] = ()
    covered: bool = True


_SKIPPED = CheckResult(None)
_PASSED = CheckResult(True)
_FOLLOW_UP = {
    "missing_index": "Check the same query's latency, connection hold, plan, and applicable index metadata before pool exhaustion.",
    "unreturned_connections": "Check checkout, request completion, and connection state with complete lifecycle coverage.",
}


def follow_up_for(mechanism: str | None) -> str:
    return _FOLLOW_UP.get(mechanism, "Collect linked observations to identify the source and distinguish its mechanism.")


def read_current(ledger: EvidenceLedger, context: RunContext, identifier: str) -> Evidence | None:
    record = ledger.read(context, identifier)
    if record is None:
        return None
    request_window = TimeWindow(start=context.request.window_start, end=context.request.window_end)
    if (record.run_id != context.run_id or record.entity not in context.allowed_services
            or not record.applies_to(request_window) or not record.applies_to(record.query_window)):
        return None
    if (record.source.startswith("snapshot:")
            and record.source.rsplit(":", 1)[0] != f"snapshot:{context.dataset_snapshot_id}"):
        return None
    return record


def observed_evidence(
    ledger: EvidenceLedger, context: RunContext, results: tuple[ToolResult, ...],
) -> dict[str, Evidence]:
    identifiers = {identifier for result in results if result.status == ToolStatus.OK
                   for identifier in result.evidence_ids}
    return {identifier: record for identifier in sorted(identifiers)
            if (record := read_current(ledger, context, identifier)) is not None}


def _modality(record: Evidence) -> str:
    return record.source.rsplit(":", 1)[-1] if record.source.startswith("snapshot:") else ""


def _identifier(record: Evidence, key: str) -> str | None:
    value = record.content.get(key)
    return value if isinstance(value, str) and value.strip() else None


def _number(record: Evidence, key: str) -> float:
    value = record.content.get(key)
    return value if type(value) is int or (type(value) is float and isfinite(value)) else 0


def _same_scope(*records: Evidence) -> bool:
    return all(
        len({value for record in records if (value := _identifier(record, key)) is not None}) <= 1
        for key in ("database_id", "pool_id")
    )


def _full_pool(record: Evidence) -> bool:
    return (record.event_time is not None and _modality(record) == "metrics"
            and record.content.get("signal") == "pool_in_use"
            and _number(record, "value") >= _number(record, "capacity") > 0)


def _query_holds(records: tuple[Evidence, ...]):
    # The controlled M0 snapshots use multi-second latency and hold observations.
    pools = [record for record in records if _full_pool(record)]
    latencies = [
        record for record in records if _modality(record) == "metrics" and record.event_time
        and record.content.get("signal") == "query_latency_ms" and _number(record, "value") >= 1000
    ]
    holds = [
        record for record in records if _modality(record) == "diagnostics" and record.event_time
        and _identifier(record, "connection_id") and _number(record, "held_ms") >= 1000
    ]
    for pool, latency, hold in product(pools, latencies, holds):
        query = _identifier(latency, "query_id")
        if (query and _identifier(hold, "query_id") == query and _same_scope(pool, latency, hold)
                and latency.event_time <= hold.event_time <= pool.event_time
                and latency.event_time < pool.event_time):
            yield pool, latency, hold


def _applicable(record: Evidence, instant: datetime) -> bool:
    if record.validity is not None:
        return record.validity.start <= instant < record.validity.end
    return record.event_time == instant


def _query_connection_conflicts(
    chain: tuple[Evidence, ...], current: tuple[Evidence, ...],
) -> tuple[Evidence, ...]:
    _, latency, hold, *_ = chain
    query = _identifier(latency, "query_id")
    connection = _identifier(hold, "connection_id")
    starts = tuple(
        record for record in current if _modality(record) == "logs"
        and record.content.get("event") == "query_started" and record.event_time
        and record.event_time <= latency.event_time and _identifier(record, "query_id") == query
        and _identifier(record, "connection_id") and _same_scope(*chain, record)
    )
    if any(_identifier(record, "connection_id") == connection for record in starts):
        return ()
    return starts


def _index_chains(support: tuple[Evidence, ...], current: tuple[Evidence, ...]):
    plans = [record for record in support if _modality(record) == "diagnostics"
             and record.event_time and _identifier(record, "table") and record.content.get("access") == "seq_scan"]
    metadata = [record for record in current if _modality(record) == "diagnostics"
                and type(record.content.get("matching_index")) is bool]
    cited = {record.evidence_id for record in support}
    for (pool, latency, hold), plan in product(_query_holds(support), plans):
        query = _identifier(latency, "query_id")
        connection = _identifier(hold, "connection_id")
        table = _identifier(plan, "table")
        base = pool, latency, hold, plan
        if (_identifier(plan, "query_id") != query or not _same_scope(*base)
                or not latency.event_time <= plan.event_time <= hold.event_time):
            continue
        applicable = [
            record for record in metadata if _identifier(record, "query_id") == query
            and _identifier(record, "table") == table and _applicable(record, plan.event_time)
            and _same_scope(*base, record)
        ]
        for missing in applicable:
            if missing.evidence_id not in cited or missing.content["matching_index"]:
                continue
            chain = (*base, missing)
            conflicts = _query_connection_conflicts(chain, current) + tuple(
                record for record in applicable if record.content["matching_index"]
                and _same_scope(*chain, record)
            )
            yield _Chain(
                chain, connection,
                f"Query {query} scanned {table} without a matching index and held connection {connection} "
                "before the pool filled.",
                conflicts,
            )


def _covers(record: Evidence, start: datetime, end: datetime) -> bool:
    coverage = record.coverage
    return bool(
        not record.truncated and coverage and coverage.window
        and coverage.window.start <= start <= end < coverage.window.end
        and (coverage.expected is None or coverage.observed >= coverage.expected)
    )


def _lifecycle_chains(support: tuple[Evidence, ...], current: tuple[Evidence, ...]):
    def events(records, event):
        return [record for record in records if _modality(record) == "logs"
                and record.event_time and record.content.get("event") == event]

    pools = [record for record in support if _full_pool(record)]
    states = [record for record in current if _modality(record) == "diagnostics" and record.event_time
              and type(record.content.get("checked_out")) is bool]
    cited = {record.evidence_id for record in support}
    held = [record for record in states if record.evidence_id in cited and record.content["checked_out"]]
    returns = events(current, "return") + [record for record in states if not record.content["checked_out"]]
    for pool, checkout, ended, state in product(pools, events(support, "checkout"),
                                               events(support, "request_end"), held):
        lifecycle = checkout, ended, state
        request = _identifier(ended, "request_id")
        connection = _identifier(ended, "connection_id")
        if not (request and connection and _same_scope(pool, *lifecycle)
                and all(_identifier(record, "request_id") == request
                        and _identifier(record, "connection_id") == connection for record in lifecycle)
                and checkout.event_time < ended.event_time < state.event_time <= pool.event_time):
            continue
        conflicts = tuple(
            record for record in returns if _identifier(record, "connection_id") == connection
            and _identifier(record, "request_id") in (None, request)
            and _same_scope(pool, *lifecycle, record)
            and checkout.event_time <= record.event_time <= pool.event_time
        )
        covered = (state.content.get("lifecycle_events_complete") is True and not state.truncated
                   and all(_covers(record, checkout.event_time, state.event_time) for record in lifecycle[:2]))
        yield _Chain(
            (pool, *lifecycle), connection,
            f"Connection {connection} remained checked out after request {request} ended and before the pool filled.",
            conflicts, covered,
        )


def resolve_citations(context: RunContext, candidate: Candidate, ledger: EvidenceLedger):
    references = tuple(dict.fromkeys((*candidate.supporting_evidence_ids, *candidate.counter_evidence_ids)))
    resolved = {ref: record for ref in references
                if (record := read_current(ledger, context, ref)) is not None}
    support_ids = tuple(ref for ref in dict.fromkeys(candidate.supporting_evidence_ids) if ref in resolved)
    counter_ids = tuple(ref for ref in dict.fromkeys(candidate.counter_evidence_ids) if ref in resolved)
    rejected = tuple(f"Evidence ID {ref} is unavailable to this run, authorization, snapshot, or time window."
                     for ref in references if ref not in resolved)
    if candidate.root_cause_entity not in context.allowed_services:
        rejected += ("The proposed root-cause entity is outside the authorized scope.",)
    return CheckResult(not rejected, rejected), resolved, support_ids, counter_ids


def validate_candidate(
    context: RunContext, candidate: Candidate, ledger: EvidenceLedger, observed: dict[str, Evidence],
) -> ValidationResult:
    """Validate citations before matching M0 observations to the proposed claim."""
    hard, resolved, support_ids, counter_ids = resolve_citations(context, candidate, ledger)
    if not hard.passed:
        return ValidationResult(hard, _SKIPPED, _SKIPPED, support_ids, counter_ids)

    current = tuple(sorted(
        (record for record in (observed | resolved).values() if record.entity == candidate.root_cause_entity),
        key=lambda record: (record.source, record.source_record_id),
    ))
    support = tuple(record for record in current if record.evidence_id in support_ids)
    mechanism = candidate.mechanism
    chains = ()
    has_signal = False
    if mechanism == "missing_index":
        chains = tuple(_index_chains(support, current))
        has_signal = any(_modality(record) == "diagnostics" and record.content.get("matching_index") is False
                         for record in support)
    elif mechanism == "unreturned_connections":
        chains = tuple(_lifecycle_chains(support, current))
        has_signal = any(_modality(record) == "diagnostics" and record.content.get("checked_out") is True
                         for record in support)
    elif mechanism is None:
        chains = tuple(
            _Chain(chain, _identifier(chain[2], "connection_id"),
                   "A slow query held a connection on this entity before its pool filled.",
                   _query_connection_conflicts(chain, current))
            for chain in _query_holds(support)
        ) + tuple(_lifecycle_chains(support, current))

    # This fixture's only reportable causal indicator is the observed pool condition
    # when linked to an independently observed cause at that entity.
    if candidate.indicator not in (None, "pool_in_use"):
        return ValidationResult(_PASSED, CheckResult(False, ("The asserted indicator has no M0 support rule.",)),
                                _SKIPPED, support_ids, counter_ids)

    for chain in chains:
        # A model-designated counter-reference inside the chain makes that chain ambiguous.
        if chain.covered and not chain.counters and not any(
            record.evidence_id in counter_ids for record in chain.records
        ):
            return ValidationResult(
                _PASSED, _PASSED, _PASSED if mechanism else _SKIPPED,
                tuple(record.evidence_id for record in chain.records), counter_ids,
                chain.rationale, chain.connection_id,
            )

    conflicts = tuple(dict.fromkeys(record.evidence_id for chain in chains for record in chain.counters))
    if conflicts or any(record.evidence_id in counter_ids for chain in chains for record in chain.records):
        reason = "Current evidence conflicts with the proposed finding."
        semantic = CheckResult(False, (reason,))
    elif any(not chain.covered for chain in chains):
        reason = "Lifecycle coverage is insufficient across checkout, request completion, and observed hold."
        semantic = CheckResult(True) if mechanism else CheckResult(False, (reason,))
    else:
        reason = "Cited observations do not establish the required entity, timing, and evidence links."
        semantic = CheckResult(True) if has_signal else CheckResult(False, (reason,))
    local = CheckResult(False, (reason,)) if mechanism in _FOLLOW_UP else _SKIPPED
    return ValidationResult(_PASSED, semantic, local, support_ids, tuple(dict.fromkeys((*counter_ids, *conflicts))))
