"""Independent labels, frozen positions and missing runs remain visible."""

from pathlib import Path
import pytest

from sre_agent.domain.models import BudgetConfig
from sre_agent.evaluation.workflow_acceptance import (
    IndependentLabel, RunArtifact, WorkflowProtocol, score_paired_runs,
    validate_protocol,
)
from scripts.run_workflow_evaluation import (
    _snapshot_fingerprint, execute_protocol, prepare_evaluation, frozen_run_cost,
)
from test_runtime_profile import external_runtime
from test_workflow_acceptance import SOURCE, SOURCE_DIGEST, protected_input
from sre_agent.agent.runtime import RuntimeConfig, build_runtime
from sre_agent.storage.evidence import EvidenceLedger


def anonymous_protocol():
    categories = ("single_domain", "cross_domain", "insufficient", "counterevidence")
    groups = [{"group_id": f"a-{category}-{i}", "case_id": f"case-{category}-{i}",
        "system": "system-one" if i == 0 else "system-two", "category": category,
        "alert": "errors", "alert_service": "edge", "prompt_version": "ops-lite-v2",
        "history_checked": True, "independent_review_ref": f"review-{category}-{i}"}
        for category in categories for i in range(2)]
    arms = [{"method": method, "schedule": "workflow" if method == "business-investigation-v1"
             else "B2-baseline", "guide_mode": "off",
        "source_fingerprint": "source-sha", "model_fingerprint": "model-sha",
        "analyzer_version": "business-policy-v1", "context_version": "utf8-envelope-upper-bound-v1",
        "policy_version": "business-policy-v1", "budget": BudgetConfig().model_dump(mode="json"),
        "allowed_tools": ["query_traces", "query_metrics", "search_logs", "read_evidence"]}
        for method in ("B2-baseline", "business-investigation-v1")]
    return WorkflowProtocol.model_validate({"version": "workflow-protocol-v1", "status": "frozen",
        "development_groups": [{"group_id": f"d-{i}", "case_id": f"dev-{i}",
            "system": "system-one", "category": "single_domain", "history_checked": True,
            "alert": "errors", "alert_service": "edge", "prompt_version": "ops-lite-v2",
            "independent_review_ref": f"dev-review-{i}"} for i in range(6)],
        "acceptance_groups": groups, "arms": arms, "repeats": 2,
        "positions": [{"group_id": group["group_id"], "method": arm["method"],
            "repeat": repeat, "location": f"frozen/{group['group_id']}/{arm['method']}/{repeat}.json"}
            for group in groups for arm in arms for repeat in (1, 2)],
        "max_cost_usd": 10, "failure_policy": "retain_failed_and_missing",
        "observation_root": "frozen/observations", "labels_root": "private/answers",
        "authorization_ref": "batch-approval-1", "execution_authorized": True,
        "input_usd_per_million": 0.1, "output_usd_per_million": 0.2})


def test_anonymous_protocol_requires_isolation_groups_parity_and_cost():
    protocol = anonymous_protocol()
    assert validate_protocol(protocol).ready
    changed = protocol.model_copy(update={"acceptance_groups": protocol.acceptance_groups[:-1]})
    assert not validate_protocol(changed).ready
    leaked = protocol.model_copy(update={"labels_root": "frozen/observations/answers"})
    assert "answer_isolation" in validate_protocol(leaked).reasons
    traversed = protocol.model_copy(update={
        "labels_root": "frozen/x/../observations/answers"})
    assert "answer_isolation" in validate_protocol(traversed).reasons
    altered_arm = protocol.arms[1].model_copy(update={"model_fingerprint": "different"})
    mismatched = protocol.model_copy(update={"arms": (protocol.arms[0], altered_arm)})
    assert "arm_parity" in validate_protocol(mismatched).reasons
    wrong_schedule = protocol.model_copy(update={"arms": (
        protocol.arms[0], protocol.arms[1].model_copy(update={"schedule": "B2-baseline"}))})
    assert "schedule_pair" in validate_protocol(wrong_schedule).reasons
    reused = protocol.model_copy(update={"development_groups": (
        protocol.acceptance_groups[0], *protocol.development_groups[1:])})
    assert "group_overlap" in validate_protocol(reused).reasons


def test_paired_scoring_keeps_missing_positions_and_independent_support():
    protocol = anonymous_protocol()
    group = next(item for item in protocol.acceptance_groups if item.category == "cross_domain")
    labels = {group.group_id: IndependentLabel(group_id=group.group_id,
        determinability="applicable", correct_entity="middle", correct_mechanism=None,
        required_support_sets=(("ev1",),), counterevidence_ids=(),
        independent_review_ref="review-cross")}

    def artifact(method, status, refs=()):
        return RunArtifact(run_id=f"{method}-1", source="frozen", fingerprint="sha",
            group_id=group.group_id, method=method, repeat=1,
            allowed_services=("edge", "middle"), allowed_tools=("query_traces",),
            budget=BudgetConfig(), events=({"kind": "check", "next_check": {
                "name": "query_traces", "arguments": {"service": "middle"}},
                "result": {"status": "ok", "evidence_ids": ["ev1"]}},),
            tool_attempts=1, model_attempts=1, input_tokens=100, output_tokens=20,
            stop_reason="candidate_ready", report={"findings": [{"status": status,
                "root_cause_entity": "middle", "supporting_evidence_ids": list(refs),
                "gaps": [] if status == "supported" else ["unresolved"]}]})

    result = score_paired_runs(protocol, (artifact("B2-baseline", "insufficient_evidence"),
        artifact("business-investigation-v1", "supported", ("ev1",))), labels)
    assert result.missing_positions == len(protocol.positions) - 2
    assert result.cross_domain_closures == 0  # the second frozen repeat is still missing
    assert result.funnel.obtained >= 1 and result.funnel.confirmed == 0
    assert result.status == "incomplete"


def test_wrong_supported_finding_counts_even_beside_a_correct_one():
    protocol = anonymous_protocol()
    group = protocol.acceptance_groups[0]
    label = IndependentLabel(group_id=group.group_id, determinability="applicable",
        correct_entity="middle", required_support_sets=(("ev1",),),
        independent_review_ref="review-correct")
    run = RunArtifact(run_id="mixed", source="frozen", fingerprint="sha",
        group_id=group.group_id, method="business-investigation-v1", repeat=1,
        allowed_services=("edge", "middle"), allowed_tools=("query_traces",),
        budget=BudgetConfig(), events=(), tool_attempts=0, model_attempts=1,
        input_tokens=100, output_tokens=20, stop_reason="candidate_ready",
        report={"findings": [
            {"status": "supported", "root_cause_entity": "middle",
             "supporting_evidence_ids": ["ev1"]},
            {"status": "supported", "root_cause_entity": "edge",
             "supporting_evidence_ids": ["ev2"]}]})
    result = score_paired_runs(protocol, (run,), {group.group_id: label})
    assert result.incorrect_confirmations == 1


def test_draft_cli_writes_not_run_without_model_or_answer_access(tmp_path, monkeypatch):
    protocol = WorkflowProtocol.model_validate_json((Path(__file__).resolve().parents[2]
        / "docs/reports/investigation-workflow-evaluation-protocol.json").read_text(encoding="utf-8"))
    output = tmp_path / "batch"
    status = prepare_evaluation(protocol, output)
    assert status["status"] == "not_run"
    assert not status["ready"]
    assert (output / "readiness.json").exists()
    assert not (output / "results.jsonl").exists()


def test_baseline_schedule_uses_same_business_policy_context_and_budget(tmp_path):
    scope, reader = external_runtime(tmp_path)
    base = RuntimeConfig(version="business-investigation-v1", source_version=reader.source,
        prompt_version=scope.software_version, strategy="B2-coverage", budget=scope.budget,
        guide_mode="off", schedule="B2-baseline")
    old = build_runtime(scope, reader, EvidenceLedger(), base)
    new = build_runtime(scope, reader, EvidenceLedger(), base.model_copy(update={"schedule": "workflow"}))
    assert old.policy.version == new.policy.version
    assert old.estimator_version == new.estimator_version
    assert old.publisher.workflow and new.publisher.workflow
    assert old.strategy.initial_check.name == "rank_metrics"
    assert new.strategy.initial_check is None
    assert old.runner_kwargs(scope, EvidenceLedger()).get("workflow_state") is None
    assert new.runner_kwargs(scope, EvidenceLedger()).get("workflow_state") is not None


def test_ready_executor_uses_frozen_positions_without_reading_labels(tmp_path):
    protocol = anonymous_protocol()
    called = []

    def run_one(position, group, arm):
        called.append((position.group_id, position.method, position.repeat))
        return RunArtifact(run_id=f"{position.group_id}:{position.method}:{position.repeat}",
            source="frozen", fingerprint="sha", group_id=position.group_id,
            method=position.method, repeat=position.repeat, allowed_services=("edge",),
            allowed_tools=("query_traces",), budget=arm.budget, events=(),
            tool_attempts=0, model_attempts=0, input_tokens=0, output_tokens=0,
            stop_reason="candidate_ready")

    status = execute_protocol(protocol, tmp_path / "out", run_one)
    assert status["status"] == "completed"
    assert len(called) == len(protocol.positions) == 32
    assert len((tmp_path / "out/results.jsonl").read_text().splitlines()) == 32
    assert not Path(protocol.labels_root).exists()


def test_execution_failure_is_frozen_and_remaining_positions_stay_missing(tmp_path):
    protocol = anonymous_protocol()

    def crash(position, group, arm):
        raise RuntimeError("private provider response")

    status = execute_protocol(protocol, tmp_path / "failed", crash)
    assert status["status"] == "run_failed"
    assert status["observed_positions"] == 0
    assert "private provider response" not in str(status)
    assert (tmp_path / "failed/readiness.json").exists()


def test_executor_refuses_existing_batch_before_any_model_call(tmp_path):
    output = tmp_path / "existing"
    output.mkdir()
    (output / "results.jsonl").write_text("frozen result\n")
    called = []
    with pytest.raises(FileExistsError):
        execute_protocol(anonymous_protocol(), output, lambda *args: called.append(args))
    assert called == []
    assert (output / "results.jsonl").read_text() == "frozen result\n"


def test_draft_scoring_without_runs_is_incomplete_with_zero_denominators():
    draft = WorkflowProtocol.model_validate({"version": "workflow-protocol-v1"})
    result = score_paired_runs(draft, (), {})
    assert result.status == "incomplete"
    assert result.reasonable_unresolved.value == "not_applicable"


def test_frozen_run_cost_uses_recorded_usage_and_protocol_prices():
    protocol = anonymous_protocol()
    assert frozen_run_cost(protocol, {"input_tokens": 100, "output_tokens": 200}) == 0.00005


def test_saved_run_requires_nonempty_authorized_service_scope():
    with pytest.raises(ValueError, match="authorized service"):
        RunArtifact(run_id="empty", source="frozen", fingerprint="sha",
            allowed_services=(), allowed_tools=("query_traces",), budget=BudgetConfig(),
            events=(), tool_attempts=0, model_attempts=0, input_tokens=0,
            output_tokens=0, stop_reason="candidate_ready")


def test_source_fingerprint_covers_observation_files_as_well_as_manifest(tmp_path):
    (tmp_path / "manifest.json").write_text('{"source":"frozen"}')
    case = tmp_path / "case-1"
    case.mkdir()
    data = case / "traces.jsonl"
    data.write_text('{"value":1}\n')
    first = _snapshot_fingerprint(tmp_path)
    data.write_text('{"value":2}\n')
    assert _snapshot_fingerprint(tmp_path) != first


def test_business_closure_cannot_borrow_baseline_delivery():
    protocol = anonymous_protocol()
    group = next(item for item in protocol.acceptance_groups if item.category == "cross_domain")
    label = IndependentLabel(group_id=group.group_id, determinability="applicable",
        correct_entity="middle", required_support_sets=(("ev1",),),
        independent_review_ref=group.independent_review_ref)
    runs = []
    for method in ("B2-baseline", "business-investigation-v1"):
        for repeat in (1, 2):
            delivered = ({"kind": "model_input", "context_manifest": {
                "required": [], "delivered": [{"evidence_id": "ev1"}]},
                "input_payload": {"messages": [], "schemas": []}},) if method == "B2-baseline" else ()
            runs.append(RunArtifact(run_id=f"{method}-{repeat}", source="frozen", fingerprint="sha",
                group_id=group.group_id, method=method, repeat=repeat,
                allowed_services=("edge", "middle"), allowed_tools=("query_traces",),
                budget=BudgetConfig(), events=delivered, tool_attempts=0,
                model_attempts=1, input_tokens=100, output_tokens=20,
                stop_reason="candidate_ready", report={"findings": [{
                    "status": "supported" if method != "B2-baseline" else "insufficient_evidence",
                    "root_cause_entity": "middle", "supporting_evidence_ids": ["ev1"],
                    "gaps": [] if method != "B2-baseline" else ["unresolved"]}]}))
    result = score_paired_runs(protocol, runs, {group.group_id: label})
    assert result.cross_domain_closures == 0
    assert result.funnel.confirmed == 0


def test_funnel_cannot_join_acquisition_and_delivery_across_repeats():
    protocol = anonymous_protocol()
    group = next(item for item in protocol.acceptance_groups if item.category == "cross_domain")
    label = IndependentLabel(group_id=group.group_id, determinability="applicable",
        correct_entity="middle", required_support_sets=(("ev1",),),
        independent_review_ref=group.independent_review_ref)
    runs = [RunArtifact(run_id=f"new-{repeat}", source="frozen", fingerprint="sha",
        group_id=group.group_id, method="business-investigation-v1", repeat=repeat,
        allowed_services=("edge", "middle"), allowed_tools=("query_traces",),
        budget=BudgetConfig(), events=({"kind": "check", "result": {
            "status": "ok", "evidence_ids": ["ev1"]}},) if repeat == 1 else
            ({"kind": "model_input", "context_manifest": {
                "delivered": [{"evidence_id": "ev1"}]}},),
        tool_attempts=1, model_attempts=1, input_tokens=100, output_tokens=20,
        stop_reason="candidate_ready") for repeat in (1, 2)]
    result = score_paired_runs(protocol, runs, {group.group_id: label})
    assert result.funnel.obtained == 1
    assert result.funnel.delivered == 0


def test_closure_requires_delivery_in_actual_saved_input():
    protocol = anonymous_protocol()
    group = next(item for item in protocol.acceptance_groups if item.category == "cross_domain")
    label = IndependentLabel(group_id=group.group_id, determinability="applicable",
        correct_entity="middle", required_support_sets=(("ev1",),),
        independent_review_ref=group.independent_review_ref)
    runs = []
    for method in ("B2-baseline", "business-investigation-v1"):
        for repeat in (1, 2):
            runs.append(RunArtifact(run_id=f"{method}-{repeat}", source="frozen",
                fingerprint="sha", group_id=group.group_id, method=method, repeat=repeat,
                allowed_services=("edge", "middle"), allowed_tools=("query_traces",),
                budget=BudgetConfig(), events=({"kind": "check", "result": {
                    "status": "ok", "evidence_ids": ["ev1"]}},
                    {"kind": "model_input", "context_manifest": {
                        "required": [], "delivered": [{"evidence_id": "ev1"}]},
                     "input_payload": {"messages": [], "schemas": []}}),
                tool_attempts=1, model_attempts=1, input_tokens=100, output_tokens=20,
                stop_reason="candidate_ready", report={"findings": [{
                    "status": "supported" if method != "B2-baseline" else "insufficient_evidence",
                    "root_cause_entity": "middle", "supporting_evidence_ids": ["ev1"]}]}))
    result = score_paired_runs(protocol, runs, {group.group_id: label})
    assert result.funnel.delivered == 0
    assert result.cross_domain_closures == 0


def test_complete_business_repeats_count_one_cross_domain_closure():
    protocol = anonymous_protocol()
    group = next(item for item in protocol.acceptance_groups if item.category == "cross_domain")
    label = IndependentLabel(group_id=group.group_id, determinability="applicable",
        correct_entity="edge", required_support_sets=(("ev1",),),
        independent_review_ref=group.independent_review_ref)
    runs = []
    for method in ("B2-baseline", "business-investigation-v1"):
        for repeat in (1, 2):
            evidence = (SOURCE | {"evidence_id": "ev1", "content_digest": SOURCE_DIGEST},)
            runs.append(RunArtifact(run_id=f"{method}-{repeat}", source="frozen",
                fingerprint="sha", group_id=group.group_id, method=method, repeat=repeat,
                allowed_services=("edge",), allowed_tools=("query_traces",),
                budget=BudgetConfig(), evidence=evidence,
                events=({"kind": "check", "result": {"status": "ok",
                    "evidence_ids": ["ev1"]}}, protected_input()),
                tool_attempts=1, model_attempts=1, input_tokens=100, output_tokens=20,
                stop_reason="candidate_ready", report={"findings": [{
                    "status": "supported" if method != "B2-baseline" else "insufficient_evidence",
                    "root_cause_entity": "edge", "supporting_evidence_ids": ["ev1"]}]}))
    result = score_paired_runs(protocol, runs, {group.group_id: label})
    assert result.cross_domain_closures == 1
    assert result.funnel.confirmed == 1
