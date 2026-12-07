"""Read-only review of a proposed claim using only acquired evidence."""

from datetime import datetime
import json

from .validation import (
    _full_pool, _identifier, _lifecycle_chains, _modality, _same_scope, observed_evidence, validate_candidate,
)


RULE_VERSION = 'local-evidence-review-v4'


def refine_review(context, candidate, feedback, results, history):
    """Keep recommendations scoped and avoid repeating completed snapshot queries."""
    feedback = feedback | {'candidate_entity': candidate.root_cause_entity}
    proposed = feedback.get('next_check')
    if feedback['status'] != 'unsupported' or not proposed:
        return feedback

    def key(check):
        arguments = dict(check['arguments'])
        for field in ('window_start', 'window_end'):
            if isinstance(arguments.get(field), str):
                try:
                    arguments[field] = datetime.fromisoformat(arguments[field].replace('Z', '+00:00')).isoformat()
                except ValueError:
                    pass
        return json.dumps([check['name'], arguments], sort_keys=True)

    completed = {key(item['check']) for item in history
                 if item['status'] in ('ok', 'empty', 'unavailable', 'rejected')}
    if key(proposed) not in completed:
        return feedback
    feedback = {k: v for k, v in feedback.items() if k != 'next_check'}
    feedback['completed_check_omitted'] = True
    observed = {r.entity for result in results for r in result.records} & context.allowed_services
    services = [*sorted(observed - {candidate.root_cause_entity}), candidate.root_cause_entity,
                *sorted(context.allowed_services - observed - {candidate.root_cause_entity})]
    external = context.software_version.startswith('ops-lite-')
    modalities = [('traces', 'inspect_trace_changes')] if external else [
        ('metrics', 'query_metrics'), ('logs', 'search_logs'), ('diagnostics', 'get_db_diagnostics')]
    for service in services:
        for modality, tool in modalities:
            if any(result.source.endswith(':'+modality) and any(r.entity == service for r in result.records)
                   for result in results):
                continue
            check = {'name': tool, 'arguments': {'service': service,
                'window_start': context.request.window_start.isoformat(),
                'window_end': context.request.window_end.isoformat()}}
            if external:
                check['arguments'] = {'service': service}
            if key(check) not in completed:
                feedback['next_check'] = check
                feedback['check_scope'] = ('proposed_entity' if service == candidate.root_cause_entity
                                           else 'alternative_authorized_service')
                return feedback
    return feedback


def review_external_candidate(context, candidate, ledger, results):
    """Use the existing error-path policy; never infer a precise injection type."""
    from .public_validation import validate_external_candidate
    feedback = {'rule_version': 'external-evidence-review-v1', 'granularity': candidate.granularity.value,
                'status': 'not_applicable', 'issues': []}
    if not context.software_version.startswith('ops-lite-'):
        return feedback
    observed = observed_evidence(ledger, context, results)
    checked = validate_external_candidate(context, candidate, ledger, observed)
    if checked.hard.passed and checked.semantic.passed:
        feedback['status'] = 'supported'
        return feedback
    feedback['status'] = 'unsupported'
    if not checked.hard.passed:
        code, detail = 'invalid_reference', ' '.join(checked.hard.reasons)
    elif candidate.mechanism or candidate.indicator:
        code, detail = 'unsupported_granularity', ('This trace policy can establish service-level propagation, '
            'not the exact fault type or a causal metric. Assess an entity-only claim with actual linked spans, '
            'or submit insufficient_evidence; do not replace the fault type with another guessed label.')
    elif candidate.counter_evidence_ids:
        code, detail = 'unresolved_counterevidence', 'The proposed claim cites unresolved counterevidence.'
    else:
        code, detail = 'missing_linked_trace_pairs', ' '.join(checked.semantic.reasons)
    feedback['issues'] = [{'code': code, 'detail': detail[:600], 'evidence_ids': list(checked.counter_evidence_ids)[:8]}]
    feedback['next_check'] = {'name': 'inspect_trace_changes', 'arguments': {'service': candidate.root_cause_entity}}
    feedback['action'] = 'resolve_or_abstain'
    return feedback


def review_candidate(context, candidate, ledger, results):
    feedback = {'rule_version': RULE_VERSION, 'granularity': candidate.granularity.value,
                'status': 'not_applicable', 'issues': []}
    if not context.software_version.startswith('local-lab-'):
        return feedback
    observed = observed_evidence(ledger, context, results)
    checked = validate_candidate(context, candidate, ledger, observed)
    records = tuple(r for r in observed.values() if r.entity == candidate.root_cause_entity)

    def issue(code, detail, records=()):
        feedback['issues'].append({'code': code, 'detail': detail,
                                   'evidence_ids': [r.evidence_id for r in records][:8]})

    def supported(check):
        return check.hard.passed and check.semantic.passed and (not candidate.mechanism or check.mechanism.passed)

    def recommend(name, **arguments):
        feedback['next_check'] = {'name': name, 'arguments': {
            'service': candidate.root_cause_entity,
            'window_start': context.request.window_start.isoformat(),
            'window_end': context.request.window_end.isoformat(), **arguments}}

    def recommend_unobserved_modality():
        for modality, name in [('metrics', 'query_metrics'), ('logs', 'search_logs'),
                               ('diagnostics', 'get_db_diagnostics')]:
            if not any(_modality(r) == modality for r in records):
                recommend(name)
                break

    if not checked.hard.passed:
        feedback['status'] = 'unsupported'
        issue('invalid_reference', ' '.join(checked.hard.reasons)[:500])
        return feedback
    if candidate.mechanism not in (None, 'unreturned_connections', 'missing_index'):
        feedback['mechanism_check'] = 'not_applicable'
        entity = candidate.model_copy(update={'mechanism': None, 'indicator': None, 'granularity': 'entity'})
        entity_check = validate_candidate(context, entity, ledger, observed)
        if entity_check.semantic.passed is False:
            feedback['status'] = 'unsupported'
            issue('unsupported_entity_claim', 'The mechanism has no applicable local rule, and the cited evidence '
                  'does not establish this service as a causal source. Pool saturation is a symptom. '
                  'Acquire distinguishing evidence or submit insufficient_evidence; changing mechanism names is not evidence.')
            recommend_unobserved_modality()
        return feedback
    if supported(checked):
        feedback['status'] = 'supported'
        return feedback
    feedback['status'] = 'unsupported'
    feedback['action'] = 'resolve_or_abstain'
    all_cited = candidate.model_copy(update={'supporting_evidence_ids': tuple(r.evidence_id for r in records)})
    complete = validate_candidate(context, all_cited, ledger, observed)
    if supported(complete):
        chosen = tuple(observed[ref] for ref in complete.supporting_evidence_ids)
        issue('citation_gap', 'Acquired observations can support this claim, but the submitted citations do not. '
              'Read and assess these records before revising the citations.', chosen)
        return feedback
    reasons = (*checked.semantic.reasons, *checked.mechanism.reasons)
    if complete.counter_evidence_ids:
        issue('unresolved_counterevidence', 'Acquired evidence conflicts with this claim.',
              tuple(observed[ref] for ref in complete.counter_evidence_ids if ref in observed))
    elif candidate.mechanism == 'unreturned_connections':
        returned = [r for r in records if r.event_time and
                    ((_modality(r) == 'diagnostics' and r.content.get('checked_out') is False)
                     or (_modality(r) == 'logs' and r.content.get('event') == 'return'))]
        ended = [r for r in records if r.event_time and _modality(r) == 'logs'
                 and r.content.get('event') == 'request_end']
        conflicts = [r for r in returned if any(
            _same_scope(r, end) and _identifier(end, 'connection_id')
            and _identifier(r, 'connection_id') == _identifier(end, 'connection_id')
            and _identifier(r, 'request_id') in (None, _identifier(end, 'request_id'))
            and end.event_time <= r.event_time for end in ended)]
        if conflicts:
            issue('unresolved_counterevidence', 'Acquired records show a return after completion for the proposed connection.',
                  conflicts)
            return feedback
        components = [
            ('missing_pool_occupancy', 'No full-pool occupancy/capacity observation has been acquired.',
             [r for r in records if _full_pool(r)]),
            ('missing_checkout', 'No connection checkout event has been acquired.',
             [r for r in records if _modality(r) == 'logs' and r.content.get('event') == 'checkout']),
            ('missing_request_end', 'No request completion event has been acquired.',
             [r for r in records if _modality(r) == 'logs' and r.content.get('event') == 'request_end']),
            ('missing_post_request_state', 'No later checked-out connection state has been established from the '
             'acquired observations. Missing return logs alone cannot establish it.',
             [r for r in records if _modality(r) == 'diagnostics' and r.content.get('checked_out') is True]),
        ]
        for code, detail, found in components:
            if not found:
                issue(code, detail)
        codes = {entry['code'] for entry in feedback['issues']}
        if 'missing_pool_occupancy' in codes:
            recommend('query_metrics', signal='pool_in_use')
        elif codes & {'missing_checkout', 'missing_request_end'}:
            recommend('search_logs')
        elif 'missing_post_request_state' in codes:
            recommend('get_db_diagnostics')
        if not feedback['issues']:
            chains = tuple(_lifecycle_chains(records, records))
            if any(not chain.covered for chain in chains):
                issue('incomplete_coverage', 'Lifecycle observations lack complete coverage across the linked interval.')
            else:
                issue('association_or_timing_mismatch', 'Available components do not form a valid same-request, '
                      'same-connection, same-pool chain with checkout before completion before observed hold.')
    if not feedback['issues']:
        issue('unsupported_claim', ' '.join(dict.fromkeys(reasons))[:500] or 'The acquired evidence does not support this claim.')
    if candidate.mechanism is None:
        recommend_unobserved_modality()
    return feedback
