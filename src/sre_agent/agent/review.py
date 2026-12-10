"""Read-only review of a proposed claim using only acquired evidence."""

from datetime import datetime
import json

from .validation import (
    _full_pool, _identifier, _lifecycle_chains, _modality, _same_scope, observed_evidence, validate_candidate,
)
from .trace_groups import assemble_trace_groups


RULE_VERSION = 'local-evidence-review-v4'


def _external_evidence_roles(context, candidate, observed):
    """Describe observed evidence roles without granting the model authority to relabel conflicts."""
    from .public_validation import _linked

    roots = tuple(record for record in observed.values()
                  if record.entity == candidate.root_cause_entity)
    edge_claims = {ref: f'edge:{index}' for index, edge in enumerate(candidate.propagation_edges)
                   for ref in edge.evidence_ids}
    roles = []
    for ref, record in observed.items():
        downstream = (record.entity != candidate.root_cause_entity
                      and any(_linked(parent, record) for parent in roots))
        if downstream:
            failing = str(record.content.get('status_code')).lower() in {'error', '2'}
            role = 'rebuttal' if failing else 'exclude_alternative'
            claim = 'finding'
        elif ref in candidate.counter_evidence_ids:
            role, claim = 'rebuttal', 'finding'
        elif ref in edge_claims or ref in candidate.supporting_evidence_ids:
            role, claim = 'support', edge_claims.get(ref, 'finding')
        else:
            role, claim = 'background', 'finding'
        roles.append({'claim': claim, 'evidence_id': ref, 'role': role})
    return roles


def _local_evidence_roles(candidate, observed):
    ended = [record for record in observed.values() if _modality(record) == 'logs'
             and record.content.get('event') == 'request_end']
    roles = []
    for ref, record in observed.items():
        returned = (_modality(record) == 'logs' and record.content.get('event') == 'return'
                    and any(_same_scope(record, end)
                            and _identifier(record, 'connection_id')
                            == _identifier(end, 'connection_id')
                            and end.event_time <= record.event_time for end in ended))
        if returned or ref in candidate.counter_evidence_ids:
            role = 'rebuttal'
        elif ref in candidate.supporting_evidence_ids:
            role = 'support'
        else:
            role = 'background'
        roles.append({'claim': 'finding', 'evidence_id': ref, 'role': role})
    return roles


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
    if proposed['name'] == 'query_trace_pairs':
        return feedback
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


def review_external_candidate(context, candidate, ledger, results, *, directional_queries=False):
    """Use the existing error-path policy; never infer a precise injection type."""
    from .public_validation import (_linked, validate_external_candidate,
                                    validate_external_candidate_v2)
    feedback = {'rule_version': 'external-evidence-review-v1', 'granularity': candidate.granularity.value,
                'status': 'not_applicable', 'issues': []}
    if not context.software_version.startswith('ops-lite-'):
        return feedback
    observed = observed_evidence(ledger, context, results)
    feedback['evidence_roles'] = _external_evidence_roles(context, candidate, observed)
    checked = (validate_external_candidate_v2 if directional_queries else validate_external_candidate)(
        context, candidate, ledger, observed)
    conditions = [{'claim': 'finding', 'condition': 'reference_integrity',
                   'status': 'satisfied' if checked.hard.passed else 'contradicted',
                   'evidence_ids': []}]
    cited = set(candidate.supporting_evidence_ids)
    for index, edge in enumerate(candidate.propagation_edges):
        if edge.source not in context.allowed_services or edge.target not in context.allowed_services:
            continue
        assembly = assemble_trace_groups(context, ledger, results,
                                         caller=edge.target, callee=edge.source)
        for phase in ('normal', 'incident'):
            state, refs = 'missing', ()
            for group in assembly.groups:
                if f'{phase}_pair_missing' in group.gaps:
                    continue
                for parent_ref in group.roles[f'{phase}_parent']:
                    for child_ref in group.roles[f'{phase}_child']:
                        parent, child = ledger.read(context, parent_ref), ledger.read(context, child_ref)
                        if parent is None or child is None or not _linked(parent, child):
                            continue
                        pair = (parent_ref, child_ref)
                        expected_error = phase == 'incident'
                        statuses_match = all((str(record.content.get('status_code')).lower() in {'error', '2'})
                                             == expected_error for record in (parent, child))
                        if not statuses_match:
                            if state == 'missing':
                                state, refs = 'contradicted', pair
                            continue
                        pair_state = ('satisfied' if all(ref in cited and ref in edge.evidence_ids for ref in pair)
                                      else 'acquired_not_cited')
                        if pair_state == 'satisfied' or state in {'missing', 'contradicted'}:
                            state, refs = pair_state, pair
            conditions.append({'claim': f'edge:{index}', 'condition': f'{phase}_pair',
                               'status': state, 'evidence_ids': list(refs)})
    feedback['conditions'] = conditions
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
        available = tuple(ref for ref, record in observed.items() if _modality(record) == 'traces')
        supplemented = candidate.model_copy(update={
            'supporting_evidence_ids': tuple(dict.fromkeys((*candidate.supporting_evidence_ids, *available))),
            'propagation_edges': tuple(edge.model_copy(update={'evidence_ids': tuple(dict.fromkeys((
                *edge.evidence_ids,
                *(ref for ref in available if observed[ref].entity in {edge.source, edge.target}),
            )))}) for edge in candidate.propagation_edges),
        })
        complete = (validate_external_candidate_v2 if directional_queries else validate_external_candidate)(
            context, supplemented, ledger, observed)
        if complete.hard.passed and complete.semantic.passed:
            feedback['issues'] = [{'code': 'citation_gap',
                'detail': 'Acquired linked spans support the claim, but the submitted edge citations omit them.',
                'evidence_ids': list(complete.supporting_evidence_ids)[:8]}]
            feedback['action'] = 'revise_citations_or_abstain'
            return feedback
        code, detail = 'missing_linked_trace_pairs', ' '.join(checked.semantic.reasons)
    feedback['issues'] = [{'code': code, 'detail': detail[:600], 'evidence_ids': list(checked.counter_evidence_ids)[:8]}]
    if directional_queries:
        scope = {'window_start': context.request.window_start.isoformat(),
                 'window_end': context.request.window_end.isoformat()}
        if any('downstream' in reason.lower() for reason in checked.semantic.reasons):
            for parent in observed.values():
                if parent.entity != candidate.root_cause_entity:
                    continue
                for child in observed.values():
                    if (child.entity in context.allowed_services and _linked(parent, child)
                            and str(child.content.get('status_code')).lower() in {'error', '2'}):
                        feedback['next_check'] = {'name': 'query_trace_pairs', 'arguments': {
                            'caller': parent.entity, 'callee': child.entity,
                            'operation': parent.content.get('span_name'), 'phase': 'normal', **scope}}
                        return feedback
        if (not any(result.source_sampled for result in results)
                and any('truncated trace' in reason.lower() for reason in checked.semantic.reasons)):
            for edge in candidate.propagation_edges:
                if edge.source not in context.allowed_services or edge.target not in context.allowed_services:
                    continue
                assembly = assemble_trace_groups(context, ledger, results,
                                                 caller=edge.target, callee=edge.source)
                group = next((group for group in assembly.groups if group.complete), None)
                if group is not None:
                    feedback['next_check'] = {'name': 'query_trace_pairs', 'arguments': {
                        'caller': edge.target, 'callee': edge.source,
                        'operation': group.caller_operation, 'phase': 'both', **scope}}
                    return feedback
        for index, edge in enumerate(candidate.propagation_edges):
            if edge.source not in context.allowed_services or edge.target not in context.allowed_services:
                continue
            assembly = assemble_trace_groups(context, ledger, results,
                                             caller=edge.target, callee=edge.source)
            group = next((group for group in assembly.groups if group.caller_operation), None)
            for phase in ('normal', 'incident'):
                condition = next((item for item in conditions if item['claim'] == f'edge:{index}'
                                  and item['condition'] == f'{phase}_pair'), None)
                if condition and condition['status'] == 'missing':
                    arguments = {'caller': edge.target, 'callee': edge.source, 'phase': phase, **scope}
                    if group is not None:
                        arguments['operation'] = group.caller_operation
                    feedback['next_check'] = {'name': 'query_trace_pairs', 'arguments': arguments}
                    return feedback
        return feedback
    caller = next((edge.target for edge in candidate.propagation_edges
                   if edge.source == candidate.root_cause_entity and edge.target in context.allowed_services),
                  candidate.root_cause_entity)
    feedback['next_check'] = {'name': 'inspect_trace_changes', 'arguments': {'service': caller}}
    feedback['action'] = 'resolve_or_abstain'
    return feedback


def review_candidate(context, candidate, ledger, results):
    feedback = {'rule_version': RULE_VERSION, 'granularity': candidate.granularity.value,
                'status': 'not_applicable', 'issues': []}
    if not context.software_version.startswith('local-lab-'):
        return feedback
    observed = observed_evidence(ledger, context, results)
    feedback['evidence_roles'] = _local_evidence_roles(candidate, observed)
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
