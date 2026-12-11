import pytest

from sre_agent.evaluation.stages import IsolatedSupport, aggregate_group_scores, score_stages


SOURCE = "snapshot:external-201:traces"
SUPPORT = frozenset((SOURCE, key) for key in ("normal-parent", "normal-child", "incident-parent", "incident-child"))
VERIFIED = {key: {"source_record_id": key[1], "entity": "app"} for key in SUPPORT}
AUDIT = IsolatedSupport(applicability="applicable", alternatives=(SUPPORT,),
                        expected_services=frozenset({"app"}), verified_records=VERIFIED,
                        required_edges={("app", "front"): SUPPORT})


def check(name, records):
    return {"kind": "check", "next_check": {"name": name, "arguments": {"service": "app"}},
            "result": {"status": "ok", "source": SOURCE,
                       "evidence_ids": [f"ev-{key}" for key in records],
                       "records": [{"source_record_id": key, "entity": "app"} for key in records]}}


def complete_row(*, tool="query_traces", visible=None):
    keys = [key for _, key in sorted(SUPPORT)]
    refs = [f"ev-{key}" for key in keys]
    return {"status": "completed", "actual_model_attempts": 1,
            "trace_preparation": {"status": "ok"},
            "events": [check(tool, keys), {"kind": "model_input",
                                            "visible_evidence_ids": refs if visible is None else visible}],
            "raw_candidate": {"status": "supported", "root_cause_entity": "app", "granularity": "entity",
                              "supporting_evidence_ids": refs,
                              "propagation_edges": [{"source": "app", "target": "front", "evidence_ids": refs}]},
            "report": {"status": "supported", "findings": [{"status": "supported",
                       "root_cause_entity": "app", "granularity": "entity",
                       "supporting_evidence_ids": refs,
                       "propagation_edges": [{"source": "app", "target": "front", "evidence_ids": refs}]}]}}


def test_correct_service_inspection_does_not_imply_support_acquired():
    row = complete_row()
    row["events"][0] = check("query_traces", ["incident-parent", "incident-child"])
    result = score_stages(row, AUDIT)
    assert result["stages"]["support_acquired"]["status"] == "not_satisfied"
    assert result["stages"]["published_valid_confirmation"]["status"] == "not_satisfied"


def test_acquired_support_omitted_from_actual_context_is_a_separate_failure():
    row = complete_row(visible=["ev-incident-parent", "ev-incident-child"])
    result = score_stages(row, AUDIT)["stages"]
    assert result["support_acquired"]["status"] == "satisfied"
    assert result["support_in_context"]["status"] == "not_satisfied"


def test_any_independently_approved_equivalent_set_visible_in_one_request_counts():
    alternate = frozenset((SOURCE, f"other-{i}") for i in range(4))
    audit = IsolatedSupport(applicability="applicable", alternatives=(SUPPORT, alternate),
        expected_services=frozenset({"app"}),
        verified_records=VERIFIED | {key: {"source_record_id": key[1], "entity": "app"}
                                      for key in alternate})
    row = complete_row(visible=[f"ev-{key[1]}" for key in alternate])
    row["events"].insert(1, check("inspect_trace_changes", [key[1] for key in alternate]))
    result = score_stages(row, audit)["stages"]
    assert result["support_acquired"]["status"] == "satisfied"
    assert result["support_in_context"]["status"] == "satisfied"


def test_specialized_tool_counts_toward_support_acquisition():
    result = score_stages(complete_row(tool="inspect_trace_changes"), AUDIT)["stages"]
    assert result["support_acquired"]["status"] == "satisfied"
    assert result["tool_preparation"]["status"] == "satisfied"


def test_zero_request_stop_is_not_model_abstention():
    row = {"status": "completed", "stop_reason": "context_limit",
           "actual_model_attempts": 0, "events": [],
           "report": {"status": "insufficient_evidence", "findings": []}}
    result = score_stages(row, AUDIT)["stages"]
    assert result["model_dispatched"]["status"] == "not_satisfied"
    assert result["published_valid_confirmation"]["status"] == "not_satisfied"


def test_old_run_fields_are_not_inferred_as_failure_or_success():
    row = {"status": "completed", "events": [], "report": {"status": "insufficient_evidence"}}
    result = score_stages(row, AUDIT)
    assert result["version"] == "evidence-stages-v1"
    assert result["stages"]["model_dispatched"]["status"] == "not_recorded"
    assert result["stages"]["support_in_context"]["status"] == "not_recorded"
    assert result["stages"]["tool_preparation"]["status"] == "not_recorded"


def test_runner_records_only_evidence_visible_in_an_actual_model_request(tmp_path):
    from test_evidence_followup import trace_case
    from sre_agent.agent.report import ReportPublisher
    from sre_agent.agent.runner import InvestigationRunner
    from sre_agent.agent.scripted import ScriptedModel
    from sre_agent.agent.strategies import DynamicStrategy
    from sre_agent.domain.models import BudgetConfig, Candidate, RunContext, RunInput
    from sre_agent.domain.ports import GenerationResponse, TokenUsage, ToolAction
    from sre_agent.storage.evidence import EvidenceLedger
    from sre_agent.tools.registry import ToolRegistry

    reader = trace_case(tmp_path, 90)
    check = ToolAction(name="query_traces", arguments={"service": "edge",
        "window_start": "2023-11-14T22:13:20Z", "window_end": "2023-11-14T22:15:20Z"})
    for limit, expected in ((24000, True), (100, False)):
        context = RunContext(run_id=f"context-{limit}", dataset_snapshot_id="c",
            software_version="test", allowed_services={"edge", "middle", "storage"},
            budget=BudgetConfig(input_tokens=limit), request=RunInput(alert="errors",
                alert_service="edge", window_start=1700000000, window_end=1700000120))
        ledger = EvidenceLedger()
        tools = ToolRegistry(context, reader, ledger=ledger)
        response = GenerationResponse(output=Candidate(root_cause_entity="edge",
            granularity="entity", status="insufficient_evidence"),
            usage=TokenUsage(input_tokens=100, output_tokens=20))
        outcome = InvestigationRunner(context, tools, ScriptedModel([response]),
                                      ReportPublisher(ledger), record_model_inputs=True).run(DynamicStrategy(check))
        requests = [event for event in outcome.events if event.kind == "model_input"]
        assert bool(requests) is expected
        assert len(requests) == len(outcome.model_attempts)
        assert [event.model_attempt_index for event in requests] == list(range(len(requests)))
        assert all(sum(event.input_estimate_components.values()) > 0
                   and set(event.input_estimate_components) == {
                       'schema', 'evidence', 'history', 'feedback', 'other'}
                   for event in requests)
        if expected:
            collected = next(event.result for event in outcome.events if event.kind == "check")
            assert set(collected.evidence_ids) <= set(requests[0].visible_evidence_ids)
            assert outcome.model_attempts[requests[0].model_attempt_index].usage.input_tokens == 100


def test_input_estimate_breaks_out_schema_evidence_history_and_feedback():
    from sre_agent.agent.context import build_context, estimate_token_components, estimate_tokens
    from sre_agent.tools.trace_pairs import TracePairQuery
    from test_external_validation import external_case

    context, _, result, candidate = external_case()
    schemas = [{"type": "function", "function": {"name": "query_trace_pairs",
        "description": "Read linked spans", "parameters": TracePairQuery.model_json_schema()}}]
    feedback = {"status": "unsupported", "issues": [{"code": "citation_gap",
        "evidence_ids": list(result.evidence_ids)}]}
    messages = build_context(context, "VERIFY", [candidate], [result], schemas,
        limit=24_000, checked_queries=[{"name": "query_traces", "arguments": {"service": "front"}}],
        evidence_review=feedback)
    parts = estimate_token_components(messages, schemas, propagation=True)
    assert all(parts[key] > 0 for key in ("schema", "evidence", "history", "feedback", "other"))
    assert sum(parts.values()) == estimate_tokens(messages, schemas, propagation=True)


def test_context_evidence_extraction_excludes_elided_ids():
    from sre_agent.agent.context import visible_evidence_ids
    import json

    state = {"observations": [{"evidence_ids": ["ev-1", "ev-2"],
        "trace_samples": [{"evidence_id": "ev-1"}, {"evidence_id": "ev-2"}],
        "context_elided_evidence_indexes": [1]}]}
    assert visible_evidence_ids([{"role": "user", "content": json.dumps(state)}]) == ("ev-1",)


def test_same_source_id_with_changed_payload_is_not_real_support():
    row = complete_row()
    row["events"][0]["result"]["records"][0]["entity"] = "spoofed"
    result = score_stages(row, AUDIT)["stages"]
    assert result["support_acquired"]["status"] == "not_satisfied"
    assert result["published_valid_confirmation"]["status"] == "not_satisfied"


def test_valid_confirmation_cannot_stitch_evidence_across_findings():
    row = complete_row()
    refs = row["raw_candidate"]["supporting_evidence_ids"]
    row["report"]["findings"] = [
        {"status": "supported", "root_cause_entity": "app", "granularity": "entity",
         "supporting_evidence_ids": refs[:2]},
        {"status": "supported", "root_cause_entity": "other", "granularity": "entity",
         "supporting_evidence_ids": refs[2:]},
    ]
    assert score_stages(row, AUDIT)["stages"]["published_valid_confirmation"]["status"] == "not_satisfied"


def test_supporting_ids_without_normal_spans_on_the_claimed_edge_are_incomplete():
    row = complete_row()
    row["report"]["findings"][0]["propagation_edges"][0]["evidence_ids"] = [
        "ev-incident-parent", "ev-incident-child"]
    assert score_stages(row, AUDIT)["stages"]["published_valid_confirmation"]["status"] == "not_satisfied"


def test_publisher_block_is_distinct_from_semantic_false_rejection_and_legacy_value():
    row = complete_row()
    row["report"] = {"status": "insufficient_evidence", "findings": []}
    row["correct_rejected"] = 7
    review = score_stages(row, AUDIT)["publication_review"]
    assert review == {"service_label_blocked": True, "semantic_false_rejection": True,
                      "legacy_correct_rejected": 7}

    row["raw_candidate"]["supporting_evidence_ids"] = ["ev-incident-parent"]
    review = score_stages(row, AUDIT)["publication_review"]
    assert review["service_label_blocked"] is True
    assert review["semantic_false_rejection"] is False


def test_rule_not_applicable_never_creates_a_valid_confirmation_or_false_rejection():
    audit = IsolatedSupport(applicability="not_applicable", alternatives=(SUPPORT,),
                            expected_services=frozenset({"app"}), verified_records=VERIFIED)
    result = score_stages(complete_row(), audit)
    assert result["stages"]["published_valid_confirmation"]["status"] == "not_satisfied"
    assert result["publication_review"]["semantic_false_rejection"] is None


def test_group_summary_weights_repeats_cases_and_groups_in_that_order():
    positions = [
        {"group": "a", "case": "a1", "variant": "full", "state": "completed",
         "applicable": True, "published": True, "valid_confirmation": True}
        for _ in range(3)
    ] + [
        {"group": "a", "case": "a2", "variant": "full", "state": "completed",
         "applicable": True, "published": False, "valid_confirmation": False},
        {"group": "b", "case": "b1", "variant": "full", "state": "failed",
         "applicable": True, "published": False, "valid_confirmation": False},
        {"group": "b", "case": "b1", "variant": "reduced", "state": "missing",
         "applicable": False, "published": False, "valid_confirmation": False},
    ]
    summary = aggregate_group_scores(positions)
    full = summary["variants"]["full"]
    assert full["planned_positions"] == 5 and full["failed_positions"] == 1
    assert full["cases"] == 3 and full["groups"] == 2
    assert full["position_confirmation_rate"] == 0.6
    assert full["case_confirmation_rate"] == 1 / 3
    assert full["group_confirmation_rate"] == 0.25
    assert full["confirmed_groups"] == 1 and full["applicable_groups"] == 2
    assert summary["variants"]["reduced"]["missing_positions"] == 1


def test_group_summary_zero_denominators_are_na_and_failures_stay_in_denominator():
    positions = [{"group": "g", "case": "c", "variant": "reduced", "state": "missing",
                  "applicable": None, "published": False, "valid_confirmation": False}]
    result = aggregate_group_scores(positions)["variants"]["reduced"]
    assert result["planned_positions"] == 1 and result["group_confirmation_rate"] == 0
    assert result["applicable_group_confirmation_rate"] is None
    assert result["confirmed_accuracy"] is None
    assert result["cost_per_valid_confirmation"] is None


def test_group_summary_rejects_inconsistent_valid_confirmation_without_publication():
    with pytest.raises(ValueError, match="valid confirmation requires publication"):
        aggregate_group_scores([{"group": "g", "case": "c", "variant": "full",
            "state": "completed", "applicable": True,
            "published": False, "valid_confirmation": True}])
