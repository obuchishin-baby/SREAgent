from sre_agent.domain.models import TimeWindow

from .validation import CheckResult, ValidationResult, _modality, _number, read_current, resolve_citations
from .trace_groups import explicit_trace_phase


def _linked(parent, child):
    return (
        parent.entity != child.entity and parent.event_time is not None and child.event_time is not None
        and parent.event_time <= child.event_time
        and bool(parent.content.get("trace_id")) and bool(parent.content.get("span_id"))
        and parent.content["trace_id"] == child.content.get("trace_id")
        and parent.content["span_id"] == child.content.get("parent_span_id")
        and parent.entity == child.content.get("parent_service")
    )


def validate_public_candidate(context, candidate, ledger, observed):
    hard, resolved, support_ids, counter_ids = resolve_citations(context, candidate, ledger)
    skipped = CheckResult(None)

    def validation(semantic, rationale=None, supporting=support_ids):
        return ValidationResult(hard, semantic, skipped, supporting, counter_ids, rationale)

    if not hard.passed:
        return validation(skipped)
    if candidate.mechanism or candidate.indicator not in (None, "latency", "latency-90"):
        return validation(CheckResult(False, ("This public trace policy does not establish the claimed mechanism or metric.",)))
    if counter_ids:
        return validation(CheckResult(False, ("The candidate cites unresolved counterevidence.",)))
    spans = [record for record in (observed | resolved).values()
             if _modality(record) == "traces" and _number(record, "duration") > 0]
    cited = [record for record in spans if record.evidence_id in support_ids]
    pairs = [(parent, child) for parent in cited if parent.entity == context.request.alert_service
             for child in cited if child.entity == candidate.root_cause_entity and _linked(parent, child)
             and child.content["duration"] <= parent.content["duration"]]
    midpoint = context.request.window_start + (context.request.window_end - context.request.window_start) / 2
    for parent, child in pairs:
        if (parent.event_time < midpoint or child.content["duration"] * 2 < parent.content["duration"]
                or any(_linked(child, other) and other.content["duration"] * 2 >= child.content["duration"]
                       for other in spans)):
            continue
        baseline = next(((earlier, short) for earlier, short in pairs if short.event_time < midpoint
                         and earlier.content["trace_id"] != parent.content["trace_id"]
                         and earlier.content["duration"] * 2 <= parent.content["duration"]
                         and short.content["duration"] * 2 <= child.content["duration"]), None)
        if baseline:
            used = tuple(record.evidence_id for record in (*baseline, parent, child))
            return validation(CheckResult(True),
                              "The cited dependency span accounts for most of the observed latency increase "
                              "on the linked alert path. The underlying mechanism remains unverified.", used)
    return validation(CheckResult(False, ("The cited trace pairs do not distinguish this service from downstream latency.",)))


def validate_external_candidate(context, candidate, ledger, observed):
    """Validate positive error propagation using current, linked raw telemetry."""
    return _validate_external_candidate(context, candidate, ledger, observed, receipt_coverage=False)


def validate_external_candidate_v2(context, candidate, ledger, observed):
    """Validate propagation against each query's scoped coverage receipt."""
    return _validate_external_candidate(context, candidate, ledger, observed, receipt_coverage=True)


def validate_external_candidate_v3(context, candidate, ledger, observed):
    """Require a supported propagation path from the proposed root to the alert."""
    return _validate_external_candidate(context, candidate, ledger, observed,
                                        receipt_coverage=True, alert_association=True)


def validate_external_candidate_v4(context, candidate, ledger, observed):
    """Also require explicitly identified healthy and incident source phases."""
    return _validate_external_candidate(context, candidate, ledger, observed,
        receipt_coverage=True, alert_association=True, explicit_phases=True)


def _validate_external_candidate(context, candidate, ledger, observed, *, receipt_coverage,
                                 alert_association=False, explicit_phases=False):
    hard, resolved, support_ids, counter_ids = resolve_citations(context, candidate, ledger)
    skipped = CheckResult(None)
    version = ("external-error-path-v4" if explicit_phases else "external-error-path-v3" if alert_association else
               "external-error-path-v2" if receipt_coverage else "external-error-path-v1")

    def reject(reason, *, mechanism=skipped):
        return ValidationResult(hard, CheckResult(False, (f"{version}: {reason}",)), mechanism,
                                support_ids, counter_ids)

    if not hard.passed:
        return ValidationResult(hard, skipped, skipped, support_ids, counter_ids)
    if counter_ids:
        return reject("Unresolved counterevidence remains.")
    if candidate.mechanism:
        return reject("Request errors do not distinguish the asserted fault injection type.",
                      mechanism=CheckResult(False, ("The precise fault type remains unverified.",)))
    if candidate.indicator:
        return reject("This error-path policy only establishes service-level propagation.")
    midpoint = context.request.window_start + (context.request.window_end - context.request.window_start) / 2
    current = observed | resolved

    def error(record):
        return str(record.content.get("status_code")).lower() in {"error", "2"}

    used = set()
    reaches_root = False
    for edge in candidate.propagation_edges:
        if edge.source not in context.allowed_services or edge.target not in context.allowed_services:
            return reject("A propagation endpoint is outside the authorized scope.")
        records = [read_current(ledger, context, ref) for ref in edge.evidence_ids]
        if not records or any(r is None or _modality(r) != "traces" for r in records):
            return reject("Propagation requires valid raw trace references.")
        pairs = [(parent, child) for parent in records for child in records
                 if parent.entity == edge.target and child.entity == edge.source and _linked(parent, child)]
        normal = [(p, c) for p, c in pairs if (
                    explicit_trace_phase(p) == explicit_trace_phase(c) == "normal" if explicit_phases
                    else p.event_time < midpoint and c.event_time < midpoint)
                  and not error(p) and not error(c)]
        incident = [(p, c) for p, c in pairs if (
                    explicit_trace_phase(p) == explicit_trace_phase(c) == "incident" if explicit_phases
                    else p.event_time >= midpoint and c.event_time >= midpoint)
                    and error(p) and error(c)]
        comparable = []
        for p, c in normal:
            for q, d in incident:
                if (p.content.get("span_name") and p.content.get("span_name") == q.content.get("span_name")
                        and c.content.get("span_name") and c.content.get("span_name") == d.content.get("span_name")):
                    comparable.append((p, c, q, d))
                    if alert_association and len(comparable) > 256:
                        return reject("Equivalent witness search limit exceeded; support remains unknown.")
        if not comparable:
            return reject("Explicit baseline and incident phases with linked same-operation pairs are required."
                          if explicit_phases else "Linked normal and incident error pairs for the same operation are required.")
        scope = TimeWindow(start=context.request.window_start, end=context.request.window_end)
        def covered_by_receipt(record, pair, phase):
            required = ({"caller": pair[0].entity, "callee": pair[1].entity,
                         "operation": pair[0].content.get("span_name"), "phase": phase},
                        {"caller": pair[0].entity, "callee": pair[1].entity,
                         "operation": pair[0].content.get("span_name"), "phase": "both"},
                        {"service": record.entity})
            return any(ledger.has_complete_query(context, record.evidence_id, scope,
                                                 required_arguments=arguments)
                       for arguments in required)

        def incomplete(chain):
            return (any(not covered_by_receipt(record, (chain[0], chain[1]), 'normal')
                        for record in chain[:2]) or
                    any(not covered_by_receipt(record, (chain[2], chain[3]), 'incident')
                        for record in chain[2:]) if receipt_coverage
                    else any(record.truncated for record in chain))

        def downstream_conflict(chain):
            return (edge.source == candidate.root_cause_entity
                    and any(_modality(other) == "traces" and _linked(chain[3], other) and error(other)
                            for other in current.values()))

        if alert_association:
            if any(downstream_conflict(chain) for chain in comparable):
                return reject("The proposed source still has an observed failing downstream dependency.")
            eligible = [chain for chain in comparable if not incomplete(chain)]
            if not eligible:
                return reject("Truncated trace samples cannot exclude an unobserved downstream source.")
            chain = min(eligible, key=lambda group: tuple(record.evidence_id for record in group))
        else:
            chain = comparable[0]
            if incomplete(chain):
                return reject("Truncated trace samples cannot exclude an unobserved downstream source.")
            if downstream_conflict(chain):
                return reject("The proposed source still has an observed failing downstream dependency.")
        used.update(record.evidence_id for record in chain)
        if edge.source == candidate.root_cause_entity:
            reaches_root = True
    if not reaches_root:
        return reject("No supported propagation edge identifies the proposed source.")
    if alert_association:
        graph = {}
        for edge in candidate.propagation_edges:
            graph.setdefault(edge.source, set()).add(edge.target)
        seen = set()
        pending = [candidate.root_cause_entity]
        while pending:
            service = pending.pop()
            if service in seen:
                continue
            seen.add(service)
            pending.extend(graph.get(service, set()) - seen)
        if context.request.alert_service not in seen:
            return reject("The supported error branch does not reach the alert service.")
    return ValidationResult(hard, CheckResult(True), skipped, tuple(sorted(used)), counter_ids,
                            f"{version}: Linked normal and incident error spans support service-level error propagation; "
                            "the underlying fault type remains unknown.", propagation_edges=candidate.propagation_edges)
