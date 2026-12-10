import importlib.util
import json

import pytest

from sre_agent.domain.models import Candidate, DiagnosisStatus, RunContext, SourceRecord, TimeWindow, ToolResult
from sre_agent.storage.evidence import EvidenceLedger


def review_api():
    assert importlib.util.find_spec('sre_agent.agent.review'), 'evidence review is missing'
    from sre_agent.agent.review import review_candidate
    return review_candidate


def capture(*, change=None, omit=()):
    window = TimeWindow(start=1700000000, end=1700000010)
    ctx = RunContext(run_id='anonymous', dataset_snapshot_id='c', software_version='local-lab-v1',
        allowed_services={'edge', 'store'}, request={'alert_service': 'edge', 'alert': 'timeouts',
        'window_start': window.start, 'window_end': window.end})
    ledger = EvidenceLedger()
    definitions = [
        ('metrics', 4, {'signal': 'pool_in_use', 'value': 2, 'capacity': 2, 'pool_id': 'px'}),
        ('logs', 1, {'event': 'checkout', 'request_id': 'r', 'connection_id': 'c1', 'pool_id': 'px'}),
        ('logs', 2, {'event': 'request_end', 'request_id': 'r', 'connection_id': 'c1', 'pool_id': 'px'}),
        ('diagnostics', 3, {'checked_out': True, 'lifecycle_events_complete': True,
                            'request_id': 'r', 'connection_id': 'c1', 'pool_id': 'px'}),
    ]
    results = []
    for n, (modality, offset, content) in enumerate(definitions):
        if n in omit:
            continue
        record = SourceRecord(source_record_id=f'record-{n}', entity='store',
            event_time=1700000000+offset, original_location='capture', content=content)
        result = ToolResult(status='ok', source=f'snapshot:c:{modality}', records=[record],
            query_window=window, coverage={'observed': 1, 'expected': 1, 'window': window})
        if change:
            result = change(n, result)
        result = result.model_copy(update={'evidence_ids': ledger.add_result(ctx, result)})
        results.append(result)
    return ctx, ledger, tuple(results)


def claim(results, **updates):
    return Candidate(root_cause_entity='store', indicator='pool_in_use', mechanism='unreturned_connections',
        granularity='mechanism', status='supported',
        supporting_evidence_ids=[ref for result in results for ref in result.evidence_ids],
        **updates)


@pytest.mark.parametrize('omit,code', [((3,), 'missing_post_request_state'), ((0,), 'missing_pool_occupancy'),
                                     ((1,), 'missing_checkout'), ((2,), 'missing_request_end')])
def test_review_identifies_the_missing_observed_link(omit, code):
    ctx, ledger, results = capture(omit=omit)
    feedback = review_api()(ctx, claim(results), ledger, results)
    assert feedback['status'] == 'unsupported'
    assert code in {issue['code'] for issue in feedback['issues']}
    assert feedback['rule_version'] and feedback['granularity'] == 'mechanism'


def test_existing_state_is_a_citation_gap_not_a_missing_observation():
    ctx, ledger, results = capture()
    candidate = claim(results[:-1])
    feedback = review_api()(ctx, candidate, ledger, results)
    assert [issue['code'] for issue in feedback['issues']] == ['citation_gap']
    assert set(feedback['issues'][0]['evidence_ids']) == set(ref for r in results for ref in r.evidence_ids)


@pytest.mark.parametrize('change,code', [
    (lambda n, r: r.model_copy(update={'truncated': n == 1}), 'incomplete_coverage'),
    (lambda n, r: r.model_copy(update={'records': (r.records[0].model_copy(update={
        'event_time': r.query_window.start}),)}) if n == 3 else r, 'association_or_timing_mismatch'),
    (lambda n, r: r.model_copy(update={'records': (r.records[0].model_copy(update={
        'content': r.records[0].content | {'connection_id': 'different'}}),)}) if n == 3 else r,
        'association_or_timing_mismatch'),
])
def test_review_does_not_misreport_available_but_inapplicable_records(change, code):
    ctx, ledger, results = capture(change=change)
    feedback = review_api()(ctx, claim(results), ledger, results)
    assert feedback['status'] == 'unsupported'
    assert code in {i['code'] for i in feedback['issues']}


def test_noncritical_gap_does_not_invalidate_a_supported_chain():
    ctx, ledger, results = capture()
    feedback = review_api()(ctx, claim(results, gaps=['Need release call site']), ledger, results)
    assert feedback['status'] == 'supported' and feedback['issues'] == []


def test_invalid_reference_and_unsupported_source_are_explicit():
    ctx, ledger, results = capture()
    candidate = claim(results).model_copy(update={'supporting_evidence_ids': ('invented',)})
    assert review_api()(ctx, candidate, ledger, results)['issues'][0]['code'] == 'invalid_reference'
    external = ctx.model_copy(update={'software_version': 'ops-lite-v2'})
    assert review_api()(external, claim(results), ledger, results)['status'] == 'not_applicable'


def test_return_evidence_remains_an_unresolved_conflict():
    ctx, ledger, results = capture()
    returned = results[1].model_copy(update={'records': (results[1].records[0].model_copy(update={
        'source_record_id': 'return', 'event_time': results[-1].records[0].event_time,
        'content': results[1].records[0].content | {'event': 'return'}}),)})
    returned = returned.model_copy(update={'evidence_ids': ledger.add_result(ctx, returned)})
    feedback = review_api()(ctx, claim(results), ledger, (*results, returned))
    assert 'unresolved_counterevidence' in {i['code'] for i in feedback['issues']}
    roles = {entry['evidence_id']: entry['role'] for entry in feedback['evidence_roles']}
    assert roles[returned.evidence_ids[0]] == 'rebuttal'


@pytest.mark.parametrize('raw_status,run_status,blocked,abstained', [
    ('supported', 'completed', True, False),
    ('insufficient_evidence', 'completed', False, True),
    ('insufficient_evidence', 'failed', False, False),
])
def test_scoring_separates_raw_abstention_and_publisher_interception(raw_status, run_status, blocked, abstained):
    assert importlib.util.find_spec('sre_agent.evaluation.candidate_review'), 'review scoring is missing'
    from sre_agent.evaluation.candidate_review import score_review
    row = {'status': run_status, 'raw_candidate': {'status': raw_status},
           'report': {'status': 'insufficient_evidence'}, 'events': []}
    result = score_review({}, row)
    assert result['model_abstained'] == abstained
    assert result['publisher_blocked'] == blocked
    assert result['initial_raw_status'] is None and result['review_attempted'] is False
    assert result['gap_explanation_correct'] is None


def test_gap_explanation_is_independently_reviewed_against_the_exact_candidate():
    assert importlib.util.find_spec('sre_agent.evaluation.candidate_review'), 'review scoring is missing'
    from sre_agent.evaluation.candidate_review import candidate_digest, score_review
    candidate = {'status': 'insufficient_evidence', 'gaps': ['post-request state is absent']}
    answer = {'gap_audits': {candidate_digest(candidate): {'correct': True, 'reason': 'state removed'}}}
    row = {'status': 'completed', 'raw_candidate': candidate, 'events': [], 'report': {'status': 'insufficient_evidence'}}
    assert score_review(answer, row)['gap_explanation_correct'] is True
    row['raw_candidate'] = candidate | {'gaps': ['Only checkout telemetry is missing']}
    assert score_review(answer, row)['gap_explanation_correct'] is None


def runner_case(tmp_path, *, full=False, requests=12):
    from sre_agent.domain.models import BudgetConfig
    from sre_agent.tools.snapshots import SnapshotReader
    from sre_agent.tools.registry import ToolRegistry
    ctx, _, results = capture(omit=() if full else (3,))
    ctx = ctx.model_copy(update={'budget': BudgetConfig(input_tokens=24000, generation_requests=requests)})
    (tmp_path/'c').mkdir()
    (tmp_path/'manifest.json').write_text(json.dumps({'source': 'local-postgresql-fault-lab', 'cases': [{
        'case_id': 'c', 'allowed_services': ['edge', 'store'], 'window': {'start': 1700000000, 'end': 1700000010},
        'modalities': {m: 'available' for m in ('logs', 'metrics', 'diagnostics')}}]}))
    for modality in ('metrics', 'logs', 'diagnostics'):
        records = [record for r in results if r.source.endswith(':'+modality) for record in r.records]
        (tmp_path/'c'/f'{modality}.jsonl').write_text('\n'.join(r.model_dump_json() for r in records))
    ledger = EvidenceLedger()
    return ctx, ledger, ToolRegistry(ctx, SnapshotReader(tmp_path), ledger=ledger)


class ReviewingModel:
    def __init__(self, context, mode='abstain'):
        self.context = context
        self.mode = mode
        self.states = []

    def generate(self, messages, schemas, remaining_tokens):
        from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
        state = json.loads(messages[1]['content'])
        self.states.append((state, bool(schemas)))
        n = len(self.states)
        shared = {'service': 'store', 'window_start': self.context.request.window_start.isoformat(),
                  'window_end': self.context.request.window_end.isoformat()}
        if n <= 3:
            output = ToolAction(name=['query_metrics', 'search_logs', 'get_db_diagnostics'][n-1], arguments=shared)
        elif state.get('evidence_review') and self.mode == 'recheck' and schemas:
            output = ToolAction(name='get_db_diagnostics', arguments=shared)
        else:
            ids = [ref for observation in state['observations'] for ref in observation['evidence_ids']]
            reviewed = bool(state.get('evidence_review'))
            output = Candidate(root_cause_entity='store', indicator='pool_in_use', mechanism='unreturned_connections',
                granularity='mechanism', status='insufficient_evidence' if reviewed and self.mode != 'stay' else 'supported',
                gaps=['Post-request connection state was not acquired'] if reviewed else ['Find release call site'],
                supporting_evidence_ids=ids)
        return GenerationResponse(output=output, usage=TokenUsage(input_tokens=100, output_tokens=30))


def run_review(ctx, ledger, tools, model, *, record_model_inputs=False):
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.report import ReportPublisher
    from sre_agent.agent.strategies import DynamicStrategy
    import inspect
    assert 'reviewer' in inspect.signature(InvestigationRunner).parameters, 'runner review injection is missing'
    review = review_api()
    return InvestigationRunner(ctx, tools, model, ReportPublisher(ledger),
        reviewer=lambda context, candidate, results: review(context, candidate, ledger, results),
        record_model_inputs=record_model_inputs).run(DynamicStrategy())


def test_feedback_changes_the_model_candidate_before_publication(tmp_path):
    ctx, ledger, tools = runner_case(tmp_path)
    model = ReviewingModel(ctx)
    outcome = run_review(ctx, ledger, tools, model)
    assert outcome.status == 'completed' and outcome.raw_candidate.status == 'insufficient_evidence'
    assert len(outcome.model_attempts) == 5 and tools.attempts == 3
    state = model.states[-1][0]
    assert state['evidence_review']['issues'][0]['code'] == 'missing_post_request_state'
    assert any(e.kind == 'hypothesis' and e.hypotheses[-1].status == 'supported' for e in outcome.events)
    assert [e.purpose for e in outcome.events if e.kind == 'evidence_review'] == ['initial', 'final']


def test_supported_chain_ignores_noncritical_gaps_without_an_extra_call(tmp_path):
    ctx, ledger, tools = runner_case(tmp_path, full=True)
    outcome = run_review(ctx, ledger, tools, ReviewingModel(ctx))
    assert outcome.final_report.status == 'supported' and len(outcome.model_attempts) == 4


@pytest.mark.parametrize('mode,attempts,raw', [('recheck', 6, 'insufficient_evidence'), ('stay', 5, 'supported')])
def test_review_is_bounded_and_never_rewrites_a_still_wrong_model_status(tmp_path, mode, attempts, raw):
    ctx, ledger, tools = runner_case(tmp_path)
    outcome = run_review(ctx, ledger, tools, ReviewingModel(ctx, mode))
    assert len(outcome.model_attempts) == attempts and tools.attempts <= 4
    assert outcome.raw_candidate.status == raw
    assert outcome.final_report.status == 'insufficient_evidence'


def test_review_stops_after_new_receipt_without_new_evidence(tmp_path):
    ctx, ledger, tools = runner_case(tmp_path)
    outcome = run_review(ctx, ledger, tools, ReviewingModel(ctx, 'recheck'))
    checks = [event for event in outcome.events if event.kind == 'check']
    assert len(checks) == 4 and checks[-1].result.status == 'empty'
    assert len(ledger.all_receipts(ctx)) >= 4
    assert len(outcome.model_attempts) == 6
    assert [event.purpose for event in outcome.events if event.kind == 'evidence_review'] == [
        'initial', 'after_check', 'final']


def test_review_treats_stronger_coverage_as_information_even_with_same_references():
    from sre_agent.agent.runner import _has_new_evidence_information
    from test_external_validation import external_case

    _, _, first, _ = external_case(truncated=True)
    exact = first.model_copy(update={'truncated': False})
    assert not _has_new_evidence_information((first,), first)
    assert _has_new_evidence_information((first,), exact)


def test_no_request_budget_preserves_candidate_and_records_skipped_review(tmp_path):
    ctx, ledger, tools = runner_case(tmp_path, requests=4)
    outcome = run_review(ctx, ledger, tools, ReviewingModel(ctx))
    assert len(outcome.model_attempts) == 4 and outcome.raw_candidate.status == 'supported'
    assert outcome.final_report.status == 'insufficient_evidence'
    assert any(e.kind == 'review_skipped' and e.stop_reason == 'model_request_limit' for e in outcome.events)


def test_unknown_model_usage_preserves_the_raw_candidate_without_claiming_abstention(tmp_path):
    from sre_agent.domain.ports import GenerationResponse

    ctx, ledger, tools = runner_case(tmp_path)

    class UnknownUsageModel(ReviewingModel):
        def generate(self, messages, schemas, tokens):
            response = super().generate(messages, schemas, tokens)
            if len(self.states) == 4:
                return GenerationResponse(output=response.output, usage=None)
            return response

    outcome = run_review(ctx, ledger, tools, UnknownUsageModel(ctx))
    assert outcome.stop_reason == 'model_usage_unknown'
    assert outcome.raw_candidate.status == 'supported'
    assert outcome.final_report.status == 'insufficient_evidence'
    assert not any(candidate.status == 'insufficient_evidence' for event in outcome.events
                   if event.kind == 'hypothesis' for candidate in event.hypotheses[-1:])


def test_context_compaction_keeps_feedback_and_its_evidence_ids():
    import inspect
    from sre_agent.agent.context import build_context
    assert 'evidence_review' in inspect.signature(build_context).parameters, 'review context is missing'
    ctx, _, results = capture()
    huge = results[-1].model_copy(update={'records': (results[-1].records[0].model_copy(update={
        'content': results[-1].records[0].content | {'noise': 'x'*20000}}),)})
    feedback = {'status': 'unsupported', 'issues': [{'code': 'citation_gap', 'evidence_ids': ['actual-ref']}]}
    messages = build_context(ctx, 'VERIFY', [claim(results)], [*results[:-1], huge], [],
                             limit=12000, evidence_review=feedback)
    state = json.loads(messages[1]['content'])
    assert state['compacted'] and state['evidence_review'] == feedback


@pytest.mark.parametrize('kind,expected,attempts', [('timeout', 'failed', 5), ('protocol', 'completed', 6)])
def test_review_failures_and_protocol_repair_use_the_original_budget(tmp_path, kind, expected, attempts):
    from sre_agent.agent.model import ModelTimeout, ModelProtocolError
    from sre_agent.domain.ports import TokenUsage
    ctx, ledger, tools = runner_case(tmp_path)
    class FailureModel(ReviewingModel):
        failed = False
        def generate(self, messages, schemas, tokens):
            if len(self.states) == 4 and not self.failed:
                self.failed = True
                error = ModelTimeout if kind == 'timeout' else ModelProtocolError
                raise error('injected model boundary failure', usage=TokenUsage(input_tokens=100, output_tokens=10))
            return super().generate(messages, schemas, tokens)
    outcome = run_review(ctx, ledger, tools, FailureModel(ctx), record_model_inputs=True)
    assert outcome.status == expected and len(outcome.model_attempts) == attempts
    assert tools.attempts == 3
    inputs = [event for event in outcome.events if event.kind == 'model_input']
    assert [event.model_attempt_index for event in inputs] == list(range(attempts))
    assert all(sum(event.input_estimate_components.values()) > 0 for event in inputs)


def test_review_is_available_through_the_real_frozen_batch_entry(tmp_path):
    import inspect
    from test_lab_pair import local_reader, refusal
    from sre_agent.evaluation.lab_diagnostics import diagnose_case
    from sre_agent.evaluation.lab_pair import run_batch
    from sre_agent.agent.scripted import ScriptedModel
    from sre_agent.domain.models import BudgetConfig
    assert 'evidence_review' in inspect.signature(diagnose_case).parameters, 'versioned lab entry is missing'
    reader = local_reader(tmp_path)
    directory = tmp_path/'results'; directory.mkdir()
    manifest = {'cases': ['local-lab-101'], 'methods': ['B2'], 'slots': ['local-lab-101:B2:1'],
        'max_runs': 1, 'max_total_cost_usd': '0.1', 'budget': BudgetConfig(input_tokens=24000, generation_requests=1).model_dump(),
        'price': {'input_per_million': '.30', 'output_per_million': '1.20'}, 'evidence_review': True}
    assert run_batch(manifest, reader, directory, ScriptedModel([refusal()]))['finished'] == 1
    row = json.loads((directory/'B2.jsonl').read_text())
    assert any(e['kind'] == 'evidence_review' for e in row['events'])


@pytest.mark.parametrize('enabled', [False, True])
def test_pair_scoring_selects_the_explicit_review_metrics_version(tmp_path, enabled):
    from sre_agent.evaluation.lab_pair import score
    (tmp_path/'results').mkdir(); (tmp_path/'answers').mkdir()
    row = {'case_id': 'case', 'status': 'completed', 'raw_candidate': {'status': 'insufficient_evidence'},
           'report': {'status': 'insufficient_evidence', 'findings': []}, 'events': []}
    (tmp_path/'results/B2.jsonl').write_text(json.dumps(row)+'\n')
    (tmp_path/'answers/case.json').write_text(json.dumps({'entity': 'store', 'mechanism': 'unreturned_connections',
        'sufficient': False, 'support_sets': []}))
    manifest = {'cases': ['case']}
    if enabled:
        manifest['review_scoring'] = 'candidate-review-v1'
    result = score(manifest, tmp_path)['B2'][0]
    assert ('model_abstained' in result) == enabled
    if enabled:
        assert result['model_abstained'] and result['review_recording'] == 'not_recorded'


def test_a_returned_state_is_counterevidence_not_a_missing_observation():
    ctx, ledger, results = capture(change=lambda n, r: r.model_copy(update={'records': (
        r.records[0].model_copy(update={'content': r.records[0].content | {'checked_out': False}}),)}) if n == 3 else r)
    feedback = review_api()(ctx, claim(results), ledger, results)
    assert [i['code'] for i in feedback['issues']] == ['unresolved_counterevidence']
    assert feedback['issues'][0]['evidence_ids'] == list(results[-1].evidence_ids)


def test_unrecognized_mechanism_still_checks_the_underlying_entity_evidence():
    ctx, ledger, results = capture(omit=(1, 2, 3))
    candidate = claim(results).model_copy(update={'mechanism': 'pool_saturation'})
    feedback = review_api()(ctx, candidate, ledger, results)
    assert feedback['status'] == 'unsupported'
    assert feedback['mechanism_check'] == 'not_applicable'
    assert feedback['issues'][0]['code'] == 'unsupported_entity_claim'
    assert feedback['next_check']['name'] == 'search_logs'


def test_metric_gap_has_an_authorized_actionable_check():
    ctx, ledger, results = capture(omit=(0,))
    feedback = review_api()(ctx, claim(results), ledger, results)
    assert feedback['next_check']['name'] == 'query_metrics'
    assert feedback['next_check']['arguments']['service'] == 'store'
    assert feedback['next_check']['arguments']['signal'] == 'pool_in_use'


def test_successful_review_query_refreshes_feedback_before_final_model_judgment(tmp_path):
    from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
    ctx, ledger, tools = runner_case(tmp_path, full=True)
    class RecoveryModel:
        calls = 0
        def generate(self, messages, schemas, tokens):
            self.calls += 1
            state = json.loads(messages[1]['content'])
            shared = {'service': 'store', 'window_start': ctx.request.window_start.isoformat(),
                      'window_end': ctx.request.window_end.isoformat()}
            if self.calls in (1, 2, 4):
                name = {1: 'search_logs', 2: 'get_db_diagnostics', 4: 'query_metrics'}[self.calls]
                output = ToolAction(name=name, arguments=shared)
            else:
                if self.calls == 5:
                    assert state['evidence_review']['issues'][0]['code'] == 'citation_gap', 'feedback was stale after successful collection'
                ids = [ref for r in state['observations'] for ref in r['evidence_ids']]
                output = Candidate(root_cause_entity='store', mechanism='unreturned_connections',
                    granularity='mechanism', status='supported', supporting_evidence_ids=ids)
            return GenerationResponse(output=output, usage=TokenUsage(input_tokens=100, output_tokens=30))
    outcome = run_review(ctx, ledger, tools, RecoveryModel())
    assert outcome.final_report.status == 'supported' and len(outcome.model_attempts) == 5


def test_source_without_review_rules_keeps_the_existing_verification_step(tmp_path):
    ctx, ledger, tools = runner_case(tmp_path, full=True)
    ctx = ctx.model_copy(update={'software_version': 'ops-lite-v2'})
    outcome = run_review(ctx, ledger, tools, ReviewingModel(ctx))
    assert len(outcome.model_attempts) == 5


def test_revisions_cannot_reserve_more_than_the_remaining_cumulative_cap(tmp_path):
    from test_lab_pair import local_reader, refusal
    from sre_agent.evaluation.lab_pair import run_batch
    from sre_agent.agent.scripted import ScriptedModel
    from sre_agent.domain.models import BudgetConfig
    reader = local_reader(tmp_path)
    directory = tmp_path/'results'; directory.mkdir()
    model = ScriptedModel([refusal()])
    manifest = {'cases': ['local-lab-101'], 'methods': ['B2'], 'slots': ['local-lab-101:B2:1'],
        'max_runs': 1, 'max_total_cost_usd': '0.05', 'previous_estimated_usd': '0.08',
        'cumulative_estimate_cap_usd': '0.1', 'budget': BudgetConfig(generation_requests=1).model_dump(),
        'price': {'input_per_million': '.30', 'output_per_million': '1.20'}}
    with pytest.raises(ValueError, match='cumulative'):
        run_batch(manifest, reader, directory, model)
    assert model.remaining == 1


def test_insufficient_candidate_still_gets_a_useful_review_check(tmp_path):
    ctx, ledger, tools = runner_case(tmp_path)
    class InitiallyUnresolved(ReviewingModel):
        def generate(self, messages, schemas, tokens):
            response = super().generate(messages, schemas, tokens)
            if isinstance(response.output, Candidate) and not json.loads(messages[1]['content']).get('evidence_review'):
                return response.model_copy(update={'output': response.output.model_copy(update={'status': DiagnosisStatus.INSUFFICIENT_EVIDENCE})})
            return response
    outcome = run_review(ctx, ledger, tools, InitiallyUnresolved(ctx))
    assert len(outcome.model_attempts) == 5
    assert outcome.raw_candidate.status == 'insufficient_evidence'
    assert any(e.purpose == 'final' for e in outcome.events if e.kind == 'evidence_review')


def test_review_can_collect_two_distinct_missing_modalities_within_the_same_budget(tmp_path):
    from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
    ctx, ledger, tools = runner_case(tmp_path, full=True)
    class PartialModel:
        calls = 0
        def generate(self, messages, schemas, tokens):
            self.calls += 1
            state = json.loads(messages[1]['content'])
            shared = {'service': 'store', 'window_start': ctx.request.window_start.isoformat(),
                      'window_end': ctx.request.window_end.isoformat()}
            name = {1: 'get_db_diagnostics', 3: 'query_metrics', 4: 'search_logs'}.get(self.calls)
            if name:
                assert schemas
                output = ToolAction(name=name, arguments=shared)
            else:
                ids = [ref for r in state['observations'] for ref in r['evidence_ids']]
                output = Candidate(root_cause_entity='store', mechanism='unreturned_connections', granularity='mechanism',
                    status='insufficient_evidence' if self.calls == 2 else 'supported', supporting_evidence_ids=ids)
            return GenerationResponse(output=output, usage=TokenUsage(input_tokens=100, output_tokens=30))
    outcome = run_review(ctx, ledger, tools, PartialModel())
    assert outcome.final_report.status == 'supported' and len(outcome.model_attempts) == 5
    assert tools.attempts == 3


def test_review_does_not_recommend_a_completed_empty_query_over_an_unchecked_alternative():
    import sre_agent.agent.review as module
    assert hasattr(module, 'refine_review'), 'review query history is missing'
    ctx, _, results = capture(omit=(1, 2, 3))
    candidate = claim(results).model_copy(update={'root_cause_entity': 'edge'})
    query = {'name': 'query_metrics', 'arguments': {'service': 'edge',
        'window_start': ctx.request.window_start.isoformat(), 'window_end': ctx.request.window_end.isoformat()}}
    feedback = {'status': 'unsupported', 'issues': [{'code': 'unsupported_claim'}], 'next_check': query}
    result = module.refine_review(ctx, candidate, feedback, results, [{'check': query, 'status': 'empty'}])
    assert result['candidate_entity'] == 'edge'
    assert result['next_check']['arguments']['service'] == 'store'
    assert result['next_check']['name'] == 'search_logs'
    assert feedback['next_check'] == query


def test_review_query_history_normalizes_time_strings_and_keeps_unqueried_filters():
    import sre_agent.agent.review as module
    assert hasattr(module, 'refine_review'), 'review query history is missing'
    ctx, _, results = capture(omit=(1, 2, 3))
    candidate = claim(results)
    query = {'name': 'query_metrics', 'arguments': {'service': 'store', 'signal': 'pool_in_use',
        'window_start': ctx.request.window_start.isoformat(), 'window_end': ctx.request.window_end.isoformat()}}
    old = {'name': query['name'], 'arguments': {k: v.replace('+00:00', 'Z') if isinstance(v, str) else v
                                               for k, v in query['arguments'].items()}}
    result = module.refine_review(ctx, candidate, {'status': 'unsupported', 'issues': [], 'next_check': query},
        results, [{'check': old, 'status': 'empty'}])
    assert result.get('next_check') != query
    filtered = old | {'arguments': old['arguments'] | {'dimensions': {'pool_id': 'different'}}}
    result = module.refine_review(ctx, candidate, {'status': 'unsupported', 'issues': [], 'next_check': query},
        results, [{'check': filtered, 'status': 'empty'}])
    assert result['next_check'] == query


@pytest.mark.parametrize('removed,mechanism,status,code', [
    (False, None, 'supported', None),
    (True, None, 'unsupported', 'missing_linked_trace_pairs'),
    (False, 'PodFailure', 'unsupported', 'unsupported_granularity'),
])
def test_external_review_uses_trace_policy_and_does_not_infer_database_mechanisms(removed, mechanism, status, code):
    import sre_agent.agent.review as module
    from test_external_validation import external_case
    assert hasattr(module, 'review_external_candidate'), 'source-appropriate trace review is missing'
    ctx, ledger, result, candidate = external_case(removed=removed, mechanism=mechanism)
    feedback = module.review_external_candidate(ctx, candidate, ledger, (result,))
    assert feedback['status'] == status
    if code:
        assert feedback['issues'][0]['code'] == code
        assert 'checked_out' not in json.dumps(feedback)


def test_external_review_reports_acquired_normal_pair_missing_from_edge_citations():
    from sre_agent.agent.review import review_external_candidate
    from test_external_validation import external_case

    ctx, ledger, result, complete = external_case()
    edge = complete.propagation_edges[0].model_copy(update={
        'evidence_ids': tuple(result.evidence_ids[2:]),
    })
    candidate = complete.model_copy(update={'propagation_edges': (edge,)})

    feedback = review_external_candidate(ctx, candidate, ledger, (result,))

    assert feedback['status'] == 'unsupported'
    assert feedback['issues'][0]['code'] == 'citation_gap'
    assert set(result.evidence_ids[:2]) <= set(feedback['issues'][0]['evidence_ids'])
    assert feedback.get('next_check') is None
    conditions = {item['condition']: item for item in feedback['conditions']
                  if item['claim'] == 'edge:0'}
    assert conditions['normal_pair']['status'] == 'acquired_not_cited'
    assert set(result.evidence_ids[:2]) <= set(conditions['normal_pair']['evidence_ids'])
    assert conditions['incident_pair']['status'] == 'satisfied'


def test_external_review_names_missing_incident_pair_per_edge():
    from sre_agent.agent.review import review_external_candidate
    from test_external_validation import external_case

    ctx, ledger, result, candidate = external_case(removed=True)
    feedback = review_external_candidate(ctx, candidate, ledger, (result,))
    conditions = {item['condition']: item for item in feedback['conditions']
                  if item['claim'] == 'edge:0'}
    assert conditions['normal_pair']['status'] == 'satisfied'
    assert conditions['incident_pair']['status'] == 'missing'


def test_directional_external_review_targets_missing_edge_phase_and_operation():
    from sre_agent.agent.review import review_external_candidate
    from test_external_validation import external_case

    ctx, ledger, result, candidate = external_case(removed=True)
    feedback = review_external_candidate(ctx, candidate, ledger, (result,), directional_queries=True)
    assert feedback['next_check'] == {'name': 'query_trace_pairs', 'arguments': {
        'caller': 'front', 'callee': 'app', 'operation': 'buy', 'phase': 'incident',
        'window_start': ctx.request.window_start.isoformat(),
        'window_end': ctx.request.window_end.isoformat()}}


def test_directional_external_review_follows_observed_failing_downstream_edge():
    from sre_agent.agent.review import review_external_candidate
    from test_external_validation import external_case

    ctx, ledger, result, candidate = external_case()
    parent = result.records[-1]
    child = parent.model_copy(update={'source_record_id': 'db-child', 'entity': 'db',
        'content': parent.content | {'span_id': 'd', 'parent_span_id': 'c', 'parent_service': 'app'}})
    expanded = result.model_copy(update={'records': (*result.records, child), 'evidence_ids': ()})
    expanded = expanded.model_copy(update={'evidence_ids': ledger.add_result(ctx, expanded)})
    feedback = review_external_candidate(ctx, candidate, ledger, (expanded,), directional_queries=True)
    assert feedback['status'] == 'unsupported'
    assert feedback['next_check']['name'] == 'query_trace_pairs'
    assert feedback['next_check']['arguments']['caller'] == 'app'
    assert feedback['next_check']['arguments']['callee'] == 'db'
    assert feedback['next_check']['arguments']['phase'] == 'normal'
    roles = {entry['evidence_id']: entry['role'] for entry in feedback['evidence_roles']}
    assert roles[expanded.evidence_ids[-1]] == 'rebuttal'


def test_healthy_downstream_span_excludes_that_alternative_without_vetoing_app():
    from sre_agent.agent.review import review_external_candidate
    from test_external_validation import external_case

    ctx, ledger, result, candidate = external_case()
    parent = result.records[-1]
    child = parent.model_copy(update={'source_record_id': 'healthy-db', 'entity': 'db',
        'content': parent.content | {'span_id': 'd', 'parent_span_id': 'c',
                                     'parent_service': 'app', 'status_code': 'Unset'}})
    unrelated = child.model_copy(update={'source_record_id': 'unrelated-db',
        'content': child.content | {'trace_id': 'unrelated', 'parent_span_id': 'other'}})
    expanded = result.model_copy(update={'records': (*result.records, child, unrelated), 'evidence_ids': ()})
    expanded = expanded.model_copy(update={'evidence_ids': ledger.add_result(ctx, expanded)})
    feedback = review_external_candidate(ctx, candidate, ledger, (expanded,))
    assert feedback['status'] == 'supported'
    roles = {entry['evidence_id']: entry for entry in feedback['evidence_roles']}
    assert roles[expanded.evidence_ids[-2]]['role'] == 'exclude_alternative'
    assert roles[expanded.evidence_ids[-2]]['claim'] == 'finding'
    assert roles[expanded.evidence_ids[-1]]['role'] == 'background'
    assert roles[expanded.evidence_ids[0]]['role'] == 'support'


@pytest.mark.parametrize('status', ['empty', 'unavailable', 'ok'])
def test_completed_directional_check_is_not_recommended_again(status):
    from sre_agent.agent.review import refine_review, review_external_candidate
    from test_external_validation import external_case

    ctx, ledger, result, candidate = external_case(removed=True)
    feedback = review_external_candidate(ctx, candidate, ledger, (result,), directional_queries=True)
    check = feedback['next_check']
    refined = refine_review(ctx, candidate, feedback, [result], [{'check': check, 'status': status}])
    assert refined.get('next_check') is None
    assert refined['completed_check_omitted']


def test_incomplete_trace_coverage_requests_precise_pair_requery():
    from sre_agent.agent.review import review_external_candidate
    from test_external_validation import external_case

    ctx, ledger, result, candidate = external_case(truncated=True)
    feedback = review_external_candidate(ctx, candidate, ledger, (result,), directional_queries=True)
    assert feedback['status'] == 'unsupported'
    assert feedback['next_check']['name'] == 'query_trace_pairs'
    assert feedback['next_check']['arguments']['caller'] == 'front'
    assert feedback['next_check']['arguments']['callee'] == 'app'
    assert feedback['next_check']['arguments']['operation'] == 'buy'
    assert feedback['next_check']['arguments']['phase'] == 'both'


def test_external_review_queries_caller_for_missing_upstream_pair():
    from sre_agent.agent.review import review_external_candidate
    from test_external_validation import external_case

    ctx, ledger, result, candidate = external_case(removed=True)
    feedback = review_external_candidate(ctx, candidate, ledger, (result,))

    assert feedback['issues'][0]['code'] == 'missing_linked_trace_pairs'
    assert feedback['next_check'] == {'name': 'inspect_trace_changes',
                                     'arguments': {'service': 'front'}}


def test_repeated_external_trace_check_never_falls_back_to_database_diagnostics():
    from sre_agent.agent.review import refine_review
    from test_external_validation import external_case
    ctx, _, result, candidate = external_case(removed=True)
    check = {'name': 'inspect_trace_changes', 'arguments': {'service': 'app'}}
    feedback = refine_review(ctx, candidate, {'status': 'unsupported', 'issues': [], 'next_check': check},
        [result], [{'check': check, 'status': 'ok'}])
    assert (feedback.get('next_check') or {}).get('name') in (None, 'inspect_trace_changes')


def test_external_batch_entry_enables_review_only_for_the_explicit_version(tmp_path):
    from test_evidence_followup import trace_case
    from sre_agent.evaluation.public_batch import _run_case
    from sre_agent.tools.snapshots import SnapshotReader
    from sre_agent.agent.scripted import ScriptedModel
    from sre_agent.domain.ports import GenerationResponse, TokenUsage
    from sre_agent.domain.models import BudgetConfig
    trace_case(tmp_path, 90)
    path = tmp_path/'manifest.json';m=json.loads(path.read_text());m['source']='ops-lite-telemetry-v1';path.write_text(json.dumps(m))
    candidate=Candidate(root_cause_entity='middle',granularity='entity',status='insufficient_evidence',gaps=['linked evidence missing'])
    response=GenerationResponse(output=candidate,usage=TokenUsage(input_tokens=100,output_tokens=30))
    row=_run_case({'alert_service':'edge','alert':'errors','prompt_version':'ops-lite-v2'},SnapshotReader(tmp_path),
        ScriptedModel([response,response]),BudgetConfig(input_tokens=24000), 'c','review-entry',
        {'strategy':'B2-coverage','knowledge_mode':'off','knowledge_version':None,'evidence_review':True},None)
    assert any(e['kind']=='evidence_review' for e in row['events'])


def test_explicit_directional_profile_connects_tool_review_and_v2_publisher(tmp_path):
    from test_evidence_followup import trace_case
    from sre_agent.evaluation.public_batch import _run_case
    from sre_agent.tools.snapshots import SnapshotReader
    from sre_agent.domain.ports import GenerationResponse, TokenUsage
    from sre_agent.domain.models import BudgetConfig

    trace_case(tmp_path, 90)
    manifest_path = tmp_path/'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest['source'] = 'ops-lite-telemetry-v1'
    manifest_path.write_text(json.dumps(manifest))

    class ProbeModel:
        def __init__(self):
            self.menus = []

        def generate(self, messages, schemas, max_tokens):
            self.menus.append({item['function']['name'] for item in schemas})
            return GenerationResponse(output=Candidate(root_cause_entity='middle',
                granularity='entity', status='insufficient_evidence',
                gaps=['linked pairs still needed']), usage=TokenUsage(input_tokens=100, output_tokens=30))

    model = ProbeModel()
    row = _run_case({'alert_service': 'edge', 'alert': 'errors', 'prompt_version': 'ops-lite-v2'},
        SnapshotReader(tmp_path), model, BudgetConfig(input_tokens=24000), 'c', 'directional-entry',
        {'strategy': 'B2-coverage', 'knowledge_mode': 'off', 'knowledge_version': None,
         'evidence_review': True, 'trace_pairs_v2': True}, None)
    assert any('query_trace_pairs' in names for names in model.menus)
    assert any(e['kind'] == 'evidence_review' and 'conditions' in e['review']
               for e in row['events'])
    assert row['validator_version'] == 'external-error-path-v2'


def test_external_frozen_manifest_enables_the_review_profile(tmp_path):
    from test_evidence_followup import trace_case
    from sre_agent.evaluation.ops_batch import run_batch
    from sre_agent.tools.snapshots import SnapshotReader
    from sre_agent.agent.scripted import ScriptedModel
    from sre_agent.domain.ports import GenerationResponse, TokenUsage
    from sre_agent.domain.models import BudgetConfig
    trace_case(tmp_path, 90)
    p=tmp_path/'manifest.json';m=json.loads(p.read_text());m['source']='ops-lite-telemetry-v1';p.write_text(json.dumps(m))
    response=GenerationResponse(output=Candidate(root_cause_entity='middle',granularity='entity',
        status='insufficient_evidence',gaps=['linked observations required']),usage=TokenUsage(input_tokens=100,output_tokens=30))
    output=tmp_path/'results';output.mkdir()
    manifest={'cases':['c'],'methods':['B2-coverage'],'slots':['c:B2-coverage:1'],'alerts':{'c':'edge'},
        'alert':'errors','prompt_version':'ops-lite-v2','max_runs':1,'max_total_cost_usd':'0.108',
        'price':{'input_per_million':'.30','output_per_million':'1.20'},
        'budget':BudgetConfig(input_tokens=24000).model_dump(),'evidence_review':True}
    result=run_batch(manifest,SnapshotReader(tmp_path),output,ScriptedModel([response,response]))
    assert result['failed']==0
    row=json.loads((output/'B2-coverage.jsonl').read_text())
    assert any(e['kind']=='evidence_review' for e in row['events'])


@pytest.mark.parametrize('limit', [13000, 8000])
def test_wide_trace_context_keeps_a_linked_normal_incident_core_and_counterreferences(limit):
    from sre_agent.agent.context import build_context, estimate_tokens
    from test_external_validation import external_case
    ctx, _, original, _ = external_case()
    base = list(original.records)
    noise = [SourceRecord(source_record_id=f'noise-{n}', entity='front', event_time=1700000000+n,
        original_location='trace', content={'trace_id':f'unlinked-{n}','span_id':f's-{n}',
        'phase':'normal' if n<18 else 'abnormal','span_name':'operation-'+'x'*300}) for n in range(36)]
    records = [*noise[:18],*base[:2],*noise[18:],*base[2:]]
    window = original.query_window
    result=ToolResult(status='ok',source='snapshot:external-999:traces',records=records,
        query_window=window,coverage={'observed':len(records),'expected':len(records),'window':window})
    ledger=EvidenceLedger();refs=ledger.add_result(ctx,result);result=result.model_copy(update={'evidence_ids':refs})
    hypothesis=Candidate(root_cause_entity='app',granularity='entity',status='insufficient_evidence',
        counter_evidence_ids=[refs[0]],gaps=['check linked spans'])
    messages=build_context(ctx,'VERIFY',[hypothesis],[result],[],limit=limit)
    assert estimate_tokens(messages,[])<=limit
    state=json.loads(messages[1]['content']);summary=state['observations'][0]
    kept={r['evidence_id'] for r in summary['trace_samples']}
    required={ref for r,ref in zip(records,refs) if r.source_record_id in {'np','nc','ap','ac'}}
    assert required <= kept and refs[0] in kept
    assert len(kept)<len(records) and set(summary['evidence_ids'])==set(refs)
    assert not summary['truncated']
    assert summary.get('context_omitted_evidence_ids') or summary.get('context_elided_evidence_indexes')
    if limit==8000:
        assert state['scope_windows'][summary['query_window']['window_ref']] == result.model_dump(mode='json')['query_window']
        assert all(summary['evidence_ids'][i] in refs for i in summary['context_elided_evidence_indexes'])
        assert {state['allowed_services'][i] for i in state['unverified_service_indexes']} == {'db'}
    assert all(ledger.read(ctx,ref) is not None for ref in refs)


def test_public_model_menu_omits_absent_modalities_but_dispatch_still_reports_unavailable(tmp_path):
    from test_evidence_followup import trace_case
    from sre_agent.tools.snapshots import SnapshotReader
    from sre_agent.tools.registry import ToolRegistry
    reader=trace_case(tmp_path,90)
    ctx=RunContext(run_id='menu',dataset_snapshot_id='c',software_version='ops-lite-v2',
        allowed_services={'edge','middle','storage'},request={'alert_service':'edge','alert':'errors',
        'window_start':1700000000,'window_end':1700000120})
    tools=ToolRegistry(ctx,reader,ledger=EvidenceLedger(),ranked=True,followup=True,semantic_metrics=True)
    names={s['function']['name'] for s in tools.schemas()}
    assert 'query_traces' in names and 'inspect_trace_changes' in names
    assert not {'get_db_diagnostics','get_topology'} & names
    result=tools.dispatch('get_db_diagnostics',{'service':'edge','window_start':1700000000,'window_end':1700000120})
    assert result.status=='unavailable'


def test_wire_schema_compaction_preserves_real_title_properties_and_constraints():
    from sre_agent.agent.model import wire_tools
    schema={'type':'object','title':'Long diagnostic schema annotation','properties':{
        'title':{'type':'string','title':'Human label','minLength':2},
        'value':{'type':'object','const':{'title':'literal value'},'default':{'title':'default value'}}},
        'required':['title'],'additionalProperties':False}
    payload=wire_tools([{'type':'function','function':{'name':'read_sample','parameters':schema}}])
    parameters=payload[0]['function']['parameters']['properties']['decision']['anyOf'][0]['properties']['arguments']
    assert parameters=={'type':'object','properties':{
        'title':{'type':'string','minLength':2},
        'value':{'type':'object','const':{'title':'literal value'},'default':{'title':'default value'}}},
        'required':['title'],'additionalProperties':False}
