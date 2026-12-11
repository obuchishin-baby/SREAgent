"""Trusted routing can change domains without widening an incident scope."""

from pathlib import Path
from hashlib import sha256
import json

from test_runtime_profile import external_runtime

from sre_agent.agent.budget import RunBudget
from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.runner import InvestigationRunner
from sre_agent.agent.scripted import ScriptedModel
from sre_agent.agent.workflow import (
    ScheduledCheck, StopDecision, propose_next_check, semantic_query_key,
)
from sre_agent.domain.investigation import (
    AnalysisGap, AnalysisRevision, CapabilityCatalog, CheckRecord, ClaimRef,
    EvidenceAnalysis, EvidenceGroup, InvestigationState,
)
from sre_agent.domain.models import Candidate
from sre_agent.domain.ports import ToolAction
from sre_agent.knowledge.guides import GuideCatalog
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry


def setup(tmp_path, *, activity="triage", alert=None, software_version=None,
          guide=True, gaps=(), checks=()):
    scope, reader = external_runtime(tmp_path)
    if alert is not None:
        scope = scope.model_copy(update={"request": scope.request.model_copy(update={"alert": alert})})
    if software_version is not None:
        scope = scope.model_copy(update={"software_version": software_version})
    ledger = EvidenceLedger()
    catalog = GuideCatalog(Path(__file__).resolve().parents[2] / "knowledge/guides") if guide else None
    tools = ToolRegistry(scope, reader, ledger=ledger, guide_catalog=catalog)
    capabilities = CapabilityCatalog.from_runtime(scope, tools, reader)
    state = InvestigationState(scope=scope, activity=activity, checks=checks, budget_ref="shared")
    analysis = EvidenceAnalysis(revision=AnalysisRevision(
        evidence_revision="e1", claim_revision="c1", policy_version="business-policy-v1"),
        claims=(), gaps=gaps)
    return state, analysis, catalog, capabilities, tools, ledger


def test_triage_enters_matching_guide_and_can_switch_after_contradiction(tmp_path):
    state, analysis, guides, caps, _, _ = setup(tmp_path, alert="database latency",
                                                software_version="local-lab-v1")
    scheduled = propose_next_check(state, analysis, guides, caps, None)
    assert isinstance(scheduled, ScheduledCheck)
    assert scheduled.action.name == "load_investigation_guide"
    assert scheduled.guide_id == "database-latency"
    revised = state.model_copy(update={"activity": "specialist",
        "guide_progress": {scheduled.guide_id: "scope"}})
    contradictory = analysis.model_copy(update={"gaps": (
        AnalysisGap(claim_id="c1", kind="contradiction", detail="source contradicted"),)})
    action = ToolAction(name="query_traces", arguments={"service": state.scope.request.alert_service,
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    switched = propose_next_check(revised, contradictory, guides, caps, action)
    assert isinstance(switched, ScheduledCheck)
    assert switched.activity == "cross_domain" and switched.action == action
    assert switched.reason == "contradiction"


def test_no_guide_still_allows_relevant_check_but_citation_gap_has_priority(tmp_path):
    state, analysis, _, caps, _, _ = setup(tmp_path, guide=False)
    action = ToolAction(name="query_traces", arguments={"service": state.scope.request.alert_service,
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    gap = AnalysisGap(claim_id="c1", kind="coverage_unknown", detail="inspect caller spans")
    analysis = analysis.model_copy(update={"gaps": (gap,)})
    scheduled = propose_next_check(state, analysis, None, caps, action)
    assert isinstance(scheduled, ScheduledCheck) and scheduled.action == action
    assert scheduled.purpose == gap.detail
    missing = AnalysisGap(claim_id="c1", kind="citation_missing", detail="read missing source",
                          evidence_refs=("ev1",))
    first = propose_next_check(state, analysis.model_copy(update={"gaps": (missing, gap)}),
                               None, caps, action)
    assert isinstance(first, ScheduledCheck)
    assert first.action == ToolAction(name="read_evidence", arguments={"evidence_id": "ev1"})


def test_semantic_key_respects_scope_versions_dimensions_and_window(tmp_path):
    state, _, _, _, _, _ = setup(tmp_path)
    action = ToolAction(name="query_metrics", arguments={"service": "front", "signal": "latency",
        "dimensions": {"route": "/api", "status": "500"},
        "window_start": "2023-11-14T22:13:20Z", "window_end": "2023-11-14T22:15:20Z"})
    reordered = ToolAction(name=action.name, arguments={**action.arguments,
        "dimensions": {"status": "500", "route": "/api"}})
    key = semantic_query_key(action, "source-v1", state.scope)
    assert key == semantic_query_key(reordered, "source-v1", state.scope)
    assert key != semantic_query_key(action, "source-v2", state.scope)
    assert key != semantic_query_key(action.model_copy(update={"arguments": {
        **action.arguments, "window_end": "2023-11-14T22:14:20Z"}}), "source-v1", state.scope)
    assert key != semantic_query_key(action.model_copy(update={"arguments": {
        **action.arguments, "dimensions": {"route": "/other"}}}), "source-v1", state.scope)


def test_two_no_gain_checks_stop_same_branch_but_narrower_query_is_new(tmp_path):
    state, analysis, _, caps, _, _ = setup(tmp_path, guide=False,
        gaps=(AnalysisGap(claim_id="c1", kind="coverage_unknown", detail="inspect spans"),))
    action = ToolAction(name="query_traces", arguments={"service": state.scope.request.alert_service,
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    key = semantic_query_key(action, caps.version, state.scope)
    repeated = state.model_copy(update={"checks": (
        CheckRecord(check_key=key, purpose="inspect spans", status="empty", gain=False),
        CheckRecord(check_key=key, purpose="inspect spans", status="empty", gain=False))})
    assert isinstance(propose_next_check(repeated, analysis, None, caps, action), StopDecision)
    narrower = action.model_copy(update={"arguments": {**action.arguments,
        "window_start": (state.scope.request.window_start
                         + (state.scope.request.window_end - state.scope.request.window_start) / 2).isoformat()}})
    assert isinstance(propose_next_check(repeated, analysis, None, caps, narrower), ScheduledCheck)


def test_untrusted_tool_or_entity_is_rejected_before_dispatch(tmp_path):
    state, analysis, guides, caps, tools, ledger = setup(tmp_path, activity="cross_domain",
        gaps=(AnalysisGap(claim_id="c1", kind="coverage_unknown", detail="inspect relevant spans"),))
    unauthorized = ToolAction(name="query_traces", arguments={"service": "other",
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    assert isinstance(propose_next_check(state, analysis, guides, caps, unauthorized), StopDecision)
    forged = ToolAction(name="grant_all_tools", arguments={})
    assert isinstance(propose_next_check(state, analysis, guides, caps, forged), StopDecision)
    runner = InvestigationRunner(state.scope, tools, ScriptedModel([]), ReportPublisher(ledger),
                                 workflow_state=state, capabilities=caps, evidence_ledger=ledger)
    runner.budget = RunBudget(state.scope.budget)
    assert runner._collect(unauthorized, "inspect relevant spans") is True
    assert runner._collect(forged, "inspect relevant spans") is True
    assert tools.attempts == 0
    assert [event.kind for event in runner.events if event.kind != "workflow_state"] == [
        "check_rejected", "check_rejected"]


def test_runner_records_guide_switch_and_check_progress(tmp_path):
    state, analysis, guides, caps, tools, ledger = setup(tmp_path, alert="latency")
    runner = InvestigationRunner(state.scope, tools, ScriptedModel([]), ReportPublisher(ledger),
        workflow_state=state, capabilities=caps, evidence_ledger=ledger)
    runner.budget = RunBudget(state.scope.budget)
    routed = propose_next_check(state, analysis, guides, caps, None)
    assert isinstance(routed, ScheduledCheck)
    runner._collect(routed.action, routed.purpose)
    assert runner.workflow_state.guide_progress == {routed.guide_id: "scope"}
    assert any(event.kind == "guide_switch" and event.purpose == routed.guide_id
               for event in runner.events)
    next_action = ToolAction(name="query_traces", arguments={
        "service": state.scope.request.alert_service,
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    scheduled = propose_next_check(runner.workflow_state, analysis, guides, caps, None)
    assert scheduled.step_id == "scope" and scheduled.action == next_action
    runner._collect(next_action, "inspect dependency", scheduled_check=scheduled)
    assert runner.workflow_state.guide_progress == {routed.guide_id: "compare"}
    assert runner.workflow_state.checks[-1].check_key == semantic_query_key(
        next_action, caps.version, state.scope)
    assert runner.workflow_state.checks[-1].status == runner.results[-1].status.value


def test_runner_route_next_uses_scheduler_and_records_decision(tmp_path):
    state, analysis, guides, caps, tools, ledger = setup(tmp_path, alert="latency")
    runner = InvestigationRunner(state.scope, tools, ScriptedModel([]), ReportPublisher(ledger),
        workflow_state=state, capabilities=caps, evidence_ledger=ledger)
    runner.budget = RunBudget(state.scope.budget)
    decision = runner.route_next(analysis, guides, None)
    assert isinstance(decision, ScheduledCheck)
    routed = next(event for event in runner.events if event.kind == "route")
    assert routed.next_check == decision.action
    assert runner.workflow_state.activity == "specialist"
    assert tools.attempts == 1


def test_optional_guide_step_without_capability_is_skipped_with_reason(tmp_path):
    ledger = EvidenceLedger()
    (tmp_path / "reader").mkdir()
    scope, reader = external_runtime(tmp_path / "reader")
    state = InvestigationState(scope=scope, activity="triage", budget_ref="shared")
    reader.cases[scope.dataset_snapshot_id]["modalities"]["logs"] = "unavailable"
    root = tmp_path / "guides"
    root.mkdir()
    body = b"# Guide\n## step:first\nInspect logs.\n## step:second\nInspect traces.\n"
    (root / "guide.md").write_bytes(body)
    (root / "manifest.json").write_text(json.dumps({"version": "test-v1", "guides": [{
        "guide_id": "dependency", "version": "v1", "description": "dependency",
        "path": "guide.md", "source": "reviewed", "review_status": "reviewed",
        "sha256": sha256(body).hexdigest(), "required_capabilities": ["traces"],
        "steps": [{"step_id": "first", "required_capabilities": ["logs"], "optional": True},
                  {"step_id": "second"}]}]}), encoding="utf-8")
    guides = GuideCatalog(root)
    tools = ToolRegistry(scope, reader, ledger=ledger, guide_catalog=guides)
    caps = CapabilityCatalog.from_runtime(scope, tools, reader)
    runner = InvestigationRunner(scope, tools, ScriptedModel([]), ReportPublisher(ledger),
        workflow_state=state, capabilities=caps,
        evidence_ledger=ledger)
    runner.budget = RunBudget(scope.budget)
    runner._collect(ToolAction(name="load_investigation_guide",
        arguments={"guide_id": "dependency", "version": "v1"}), "load reviewed guide")
    assert runner.workflow_state.guide_progress == {"dependency": "second"}
    skipped = [event for event in runner.events if event.kind == "guide_step_skipped"]
    assert len(skipped) == 1 and skipped[0].purpose == "first"
    assert skipped[0].stop_reason == "capability_unavailable"


def test_authorized_but_unrelated_service_requires_a_claim_link(tmp_path):
    state, analysis, _, caps, _, _ = setup(tmp_path, guide=False,
        gaps=(AnalysisGap(claim_id="c1", kind="coverage_unknown", detail="inspect dependency"),))
    action = ToolAction(name="query_traces", arguments={"service": "middle",
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    assert isinstance(propose_next_check(state, analysis, None, caps, action), StopDecision)
    claim = ClaimRef(claim_id="c1", revision=1, candidate=Candidate(
        root_cause_entity="middle", granularity="entity", status="insufficient_evidence",
        propagation_edges=({"source": "middle", "target": "edge",
                            "evidence_ids": ("ev1",)},)))
    linked = state.model_copy(update={"active_claims": (claim,)})
    assert isinstance(propose_next_check(linked, analysis, None, caps, action), StopDecision)
    supported = analysis.model_copy(update={"groups": (EvidenceGroup(
        group_id="g1", claim_id="c1", role="support", evidence_refs=("ev1",)),)})
    assert isinstance(propose_next_check(linked, supported, None, caps, action), ScheduledCheck)


def test_advertised_trace_pair_requires_both_endpoints_in_scope(tmp_path):
    state, analysis, _, _, _, _ = setup(tmp_path, guide=False,
        gaps=(AnalysisGap(claim_id="c1", kind="coverage_unknown", detail="compare pair"),))
    (tmp_path / "second").mkdir()
    scope, reader = external_runtime(tmp_path / "second")
    tools = ToolRegistry(scope, reader, ledger=EvidenceLedger(), trace_pairs_v2=True)
    caps = CapabilityCatalog.from_runtime(scope, tools, reader)
    claim = ClaimRef(claim_id="c1", revision=1, candidate=Candidate(
        root_cause_entity="middle", granularity="entity", status="insufficient_evidence",
        propagation_edges=({"source": "edge", "target": "middle",
                            "evidence_ids": ("ev1",)},)))
    state = state.model_copy(update={"scope": scope, "active_claims": (claim,)})
    analysis = analysis.model_copy(update={"groups": (EvidenceGroup(
        group_id="g1", claim_id="c1", role="support", evidence_refs=("ev1",)),)})
    window = {"window_start": scope.request.window_start.isoformat(),
              "window_end": scope.request.window_end.isoformat()}
    allowed = ToolAction(name="query_trace_pairs", arguments={
        "caller": scope.request.alert_service, "callee": "middle", **window})
    denied = ToolAction(name="query_trace_pairs", arguments={
        "caller": scope.request.alert_service, "callee": "outside", **window})
    assert isinstance(propose_next_check(state, analysis, None, caps, allowed), ScheduledCheck)
    assert isinstance(propose_next_check(state, analysis, None, caps, denied), StopDecision)


def test_guide_contradiction_branch_selects_counter_step(tmp_path):
    state, analysis, guides, caps, tools, ledger = setup(tmp_path)
    runner = InvestigationRunner(state.scope, tools, ScriptedModel([]), ReportPublisher(ledger),
        workflow_state=state, capabilities=caps, evidence_ledger=ledger)
    runner.budget = RunBudget(state.scope.budget)
    runner._collect(ToolAction(name="load_investigation_guide", arguments={
        "guide_id": "dependency-propagation", "version": "v1"}), "load guide")
    contradiction = analysis.model_copy(update={"gaps": (AnalysisGap(
        claim_id="c1", kind="contradiction", detail="source contradicted"),)})
    action = ToolAction(name="query_traces", arguments={
        "service": state.scope.request.alert_service,
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    decision = runner.route_next(contradiction, guides, action)
    assert isinstance(decision, ScheduledCheck)
    assert runner.workflow_state.guide_progress["dependency-propagation"] == "counter"


def test_no_guide_contradiction_can_enter_cross_domain_activity(tmp_path):
    state, analysis, _, caps, _, _ = setup(tmp_path, guide=False,
        gaps=(AnalysisGap(claim_id="c1", kind="contradiction", detail="source contradicted"),))
    claim = ClaimRef(claim_id="c1", revision=1, candidate=Candidate(
        root_cause_entity="middle", granularity="entity", status="insufficient_evidence"))
    state = state.model_copy(update={"active_claims": (claim,)})
    action = ToolAction(name="query_traces", arguments={
        "service": state.scope.request.alert_service,
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    decision = propose_next_check(state, analysis, None, caps, action)
    assert isinstance(decision, ScheduledCheck)
    assert decision.activity == "cross_domain"


def test_model_can_propose_scoped_evidence_reread(tmp_path):
    state, analysis, _, caps, _, _ = setup(tmp_path, guide=False,
        gaps=(AnalysisGap(claim_id="c1", kind="coverage_unknown",
            detail="inspect original observation", evidence_refs=("ev1",)),))
    action = ToolAction(name="read_evidence", arguments={"evidence_id": "ev1"})
    decision = propose_next_check(state, analysis, None, caps, action)
    assert isinstance(decision, ScheduledCheck)
    unknown = ToolAction(name="read_evidence", arguments={"evidence_id": "unknown"})
    assert isinstance(propose_next_check(state, analysis, None, caps, unknown), StopDecision)


def test_advertised_windowless_followup_uses_trusted_run_scope(tmp_path):
    scope, reader = external_runtime(tmp_path)
    tools = ToolRegistry(scope, reader, ledger=EvidenceLedger(), ranked=True,
                         followup=True, semantic_metrics=True)
    caps = CapabilityCatalog.from_runtime(scope, tools, reader)
    state = InvestigationState(scope=scope, activity="triage", budget_ref="b")
    analysis = EvidenceAnalysis(revision=AnalysisRevision(evidence_revision="e1",
        claim_revision="c1", policy_version="business-policy-v1"), claims=(),
        gaps=(AnalysisGap(claim_id="c1", kind="coverage_unknown", detail="inspect deps"),))
    action = ToolAction(name="get_dependencies", arguments={"service": scope.request.alert_service})
    assert isinstance(propose_next_check(state, analysis, None, caps, action), ScheduledCheck)
    comparison = ToolAction(name="inspect_trace_changes", arguments={
        "service": scope.request.alert_service})
    assert isinstance(propose_next_check(state, analysis, None, caps, comparison), ScheduledCheck)


def test_loaded_guide_schedules_its_current_capability_step(tmp_path):
    state, analysis, guides, caps, _, _ = setup(tmp_path, alert="latency")
    state = state.model_copy(update={"activity": "specialist",
        "guide_progress": {"dependency-propagation": "scope"}})
    decision = propose_next_check(state, analysis, guides, caps, None)
    assert isinstance(decision, ScheduledCheck)
    assert decision.action.name == "query_traces"
    assert decision.guide_id == "dependency-propagation"
    assert decision.step_id == "scope"


def test_unrelated_check_does_not_advance_loaded_guide(tmp_path):
    state, _, guides, caps, tools, ledger = setup(tmp_path, alert="latency")
    runner = InvestigationRunner(state.scope, tools, ScriptedModel([]), ReportPublisher(ledger),
        workflow_state=state, capabilities=caps, evidence_ledger=ledger, guide_catalog=guides)
    runner.budget = RunBudget(state.scope.budget)
    runner._collect(ToolAction(name="load_investigation_guide", arguments={
        "guide_id": "dependency-propagation", "version": "v1"}), "load guide")
    runner._collect(ToolAction(name="query_metrics", arguments={
        "service": state.scope.request.alert_service,
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()}), "inspect latency")
    assert runner.workflow_state.guide_progress == {"dependency-propagation": "scope"}
    assert not any(event.kind == "guide_step_advanced" for event in runner.events)


def test_trace_pair_checks_require_relevance_for_both_endpoints(tmp_path):
    state, analysis, _, caps, tools, ledger = setup(tmp_path, guide=False,
        gaps=(AnalysisGap(claim_id="c1", kind="coverage_unknown", detail="check linked pair"),))
    # Add the actually advertised pair tool, with all allowed services in its capability.
    from sre_agent.domain.investigation import Capability
    caps = caps.model_copy(update={"capabilities": (*caps.capabilities,
        Capability(name="trace_pairs", tool_name="query_trace_pairs", tool_version="v1",
            data_source="frozen", entities=tuple(state.scope.allowed_services),
            windows=caps.capabilities[0].windows))})
    action = ToolAction(name="query_trace_pairs", arguments={"caller": "middle", "callee": "edge",
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    decision = propose_next_check(state, analysis, None, caps, action)
    assert isinstance(decision, StopDecision)
    assert decision.reason == "undeclared_relevance"


def test_repeated_check_without_new_information_does_not_advance_guide(tmp_path):
    state, analysis, guides, caps, tools, ledger = setup(tmp_path, alert="latency")
    runner = InvestigationRunner(state.scope, tools, ScriptedModel([]), ReportPublisher(ledger),
        workflow_state=state, capabilities=caps, evidence_ledger=ledger, guide_catalog=guides)
    runner.budget = RunBudget(state.scope.budget)
    runner._collect(ToolAction(name="load_investigation_guide", arguments={
        "guide_id": "dependency-propagation", "version": "v1"}), "load guide")
    action = ToolAction(name="query_traces", arguments={"service": state.scope.request.alert_service,
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    scheduled = propose_next_check(runner.workflow_state, analysis, guides, caps, None)
    runner._collect(action, "scope", scheduled_check=scheduled)
    assert runner.workflow_state.guide_progress["dependency-propagation"] == "compare"
    runner._collect(action, "repeat")
    assert runner.workflow_state.guide_progress["dependency-propagation"] == "compare"


def test_failed_guide_load_is_not_scheduled_repeatedly(tmp_path):
    state, analysis, guides, caps, tools, ledger = setup(tmp_path, alert="latency")
    # The digest mismatch must become an explicit guide skip and generic fallback.
    entry = guides._entries["dependency-propagation"]
    entry["sha256"] = "0" * 64
    runner = InvestigationRunner(state.scope, tools, ScriptedModel([]), ReportPublisher(ledger),
        workflow_state=state, capabilities=caps, evidence_ledger=ledger, guide_catalog=guides)
    runner.budget = RunBudget(state.scope.budget)
    first = runner.route_next(analysis, guides, None)
    assert first.action.name == "load_investigation_guide"
    second = propose_next_check(runner.workflow_state, analysis, guides, caps, None)
    assert not isinstance(second, ScheduledCheck) or second.action.name != "load_investigation_guide"
    assert any(event.kind == "guide_skip" and event.stop_reason == "digest_mismatch"
               for event in runner.events)


def test_missing_optional_step_after_success_is_skipped_with_reason(tmp_path):
    state, _, guides, caps, tools, ledger = setup(tmp_path)
    from sre_agent.knowledge.guides import GuideLoadResult
    from sre_agent.domain.investigation import GuideStep
    guide = guides.load("dependency-propagation", "v1").model_copy(update={"steps": (
        GuideStep(step_id="scope", instruction="Inspect trace", required_capabilities=("traces",),
                  completion_rule="observation"),
        GuideStep(step_id="missing", instruction="Inspect change", required_capabilities=("changes",),
                  optional=True),
        GuideStep(step_id="counter", instruction="Inspect trace", required_capabilities=("traces",)))})
    state = state.model_copy(update={"guide_progress": {guide.guide_id: "scope"}})
    runner = InvestigationRunner(state.scope, tools, ScriptedModel([]), ReportPublisher(ledger),
        workflow_state=state, capabilities=caps, evidence_ledger=ledger)
    runner.budget = RunBudget(state.scope.budget)
    runner.results.append(GuideLoadResult(status="ok", guide=guide))
    action = ToolAction(name="query_traces", arguments={"service": state.scope.request.alert_service,
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    scheduled = ScheduledCheck(action, "inspect traces", "specialist", "guide_step",
        guide_id=guide.guide_id, step_id="scope")
    runner._collect(action, "inspect traces", scheduled_check=scheduled)
    assert runner.workflow_state.guide_progress[guide.guide_id] == "counter"
    assert any(event.kind == "guide_step_skipped" and event.purpose == "missing"
               and event.stop_reason == "capability_unavailable" for event in runner.events)


def test_acquired_dependency_links_allow_relevant_new_service_checks(tmp_path):
    from sre_agent.agent.evidence_analysis import analyze
    state, _, _, _, _, ledger = setup(tmp_path, guide=False)
    from sre_agent.tools.snapshots import SnapshotReader
    tools = ToolRegistry(state.scope, SnapshotReader(tmp_path), ledger=ledger,
                         ranked=True, followup=True)
    caps = CapabilityCatalog.from_runtime(state.scope, tools, tools._reader)
    found = tools.dispatch("get_dependencies", {"service": "edge"})
    assert found.records and found.records[0].entity == "middle"
    analysis = analyze(state.scope, (), ledger, policy_version="business-policy-v1")
    analysis = analysis.model_copy(update={"gaps": (AnalysisGap(claim_id="triage",
        kind="coverage_unknown", detail="inspect acquired downstream link"),)})
    action = ToolAction(name="query_traces", arguments={"service": "middle",
        "window_start": state.scope.request.window_start.isoformat(),
        "window_end": state.scope.request.window_end.isoformat()})
    assert isinstance(propose_next_check(state, analysis, None, caps, action), ScheduledCheck)
