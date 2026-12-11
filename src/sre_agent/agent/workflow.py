"""Bounded first checks from trusted runtime capabilities."""

from dataclasses import dataclass
from hashlib import sha256
import json

from sre_agent.domain.investigation import AnalysisGap, CapabilityCatalog, InvestigationState
from sre_agent.domain.investigation import EvidenceAnalysis
from sre_agent.domain.models import RunContext, TimeWindow
from sre_agent.domain.ports import ToolAction
from sre_agent.knowledge.guides import GuideCatalog, GuideUnavailable


def _available(state: InvestigationState, capabilities: CapabilityCatalog):
    scope = state.scope
    for capability in capabilities.capabilities:
        if scope.request.alert_service not in capability.entities:
            continue
        if not any(window.start <= scope.request.window_start
                   and scope.request.window_end <= window.end for window in capability.windows):
            continue
        yield capability


def choose_triage_checks(state: InvestigationState, capabilities: CapabilityCatalog,
                         *, max_telemetry_calls: int = 3) -> tuple[ToolAction, ...]:
    if max_telemetry_calls < 0:
        raise ValueError("triage call bound must be nonnegative")
    scope = state.scope
    available = {capability.name: capability for capability in _available(state, capabilities)}
    alert = scope.request.alert.lower()
    if any(word in alert for word in ("latency", "slow", "延迟", "timeout", "超时")):
        priority = ("metrics", "traces", "logs", "diagnostics")
    elif any(word in alert for word in ("error", "failure", "错误", "失败")):
        priority = ("traces", "logs", "metrics", "diagnostics")
    else:
        priority = ("metrics", "logs", "traces", "diagnostics")
    shared = {"service": scope.request.alert_service,
              "window_start": scope.request.window_start.isoformat(),
              "window_end": scope.request.window_end.isoformat()}
    return tuple(ToolAction(name=available[name].tool_name, arguments=shared)
                 for name in priority if name in available)[:min(max_telemetry_calls, 3)]


def triage_capability_gaps(state: InvestigationState,
                           capabilities: CapabilityCatalog) -> tuple[AnalysisGap, ...]:
    names = {capability.name for capability in _available(state, capabilities)}
    alert = state.scope.request.alert.lower()
    gaps = []
    if any(word in alert for word in ("release", "deploy", "change", "发布", "变更")) \
            and "changes" not in names:
        gaps.append(AnalysisGap(claim_id="triage", kind="capability_unavailable",
            detail="change feed is unavailable in this run"))
    if not names.intersection({"metrics", "traces", "logs", "diagnostics"}):
        gaps.append(AnalysisGap(claim_id="triage", kind="capability_unavailable",
            detail="no authorized telemetry capability covers the alert entity and window"))
    return tuple(gaps)


@dataclass(frozen=True)
class ScheduledCheck:
    action: ToolAction
    purpose: str
    activity: str
    reason: str
    claim_id: str | None = None
    guide_id: str | None = None
    step_id: str | None = None


@dataclass(frozen=True)
class StopDecision:
    reason: str
    unresolved: tuple[str, ...] = ()


def semantic_query_key(action: ToolAction, capability_version: str, scope: RunContext) -> str:
    """Identify the complete query semantics within one trusted run scope."""
    payload = {"tool": action.name, "capability_version": capability_version,
               "source": scope.dataset_snapshot_id, "environment": scope.software_version,
               "scope": sorted(scope.allowed_services), "arguments": action.arguments}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(canonical.encode("utf-8")).hexdigest()


def action_scope_error(action: ToolAction, scope: RunContext,
                       capabilities: CapabilityCatalog, *, special_tools=()) -> str | None:
    """Reject proposed actions that trusted capabilities do not cover."""
    if action.name in special_tools:
        return None
    matches = [item for item in capabilities.capabilities if item.tool_name == action.name]
    if not matches:
        return "capability_unavailable"
    arguments = action.arguments
    if action.name == "read_evidence":
        return None if isinstance(arguments.get("evidence_id"), str) else "invalid_evidence_reference"
    services = ((arguments.get("caller"), arguments.get("callee"))
                if action.name == "query_trace_pairs" else (arguments.get("service"),))
    if any(not isinstance(service, str) or service not in scope.allowed_services
           for service in services):
        return "entity_outside_scope"
    if not any(all(service in item.entities for service in services) for item in matches):
        return "entity_outside_capability"
    if action.name in {"get_dependencies", "inspect_trace_changes",
                       "inspect_metric_changes", "search_runbooks"}:
        return None
    start, end = arguments.get("window_start"), arguments.get("window_end")
    if not isinstance(start, str) or not isinstance(end, str):
        return "window_missing"
    try:
        window = TimeWindow.model_validate({"start": start, "end": end})
    except ValueError:
        return "window_invalid"
    if window.start < scope.request.window_start or window.end > scope.request.window_end:
        return "window_outside_scope"
    if not any(any(available.start <= window.start and window.end <= available.end
                   for available in item.windows) for item in matches):
        return "window_outside_capability"
    return None


def _guide_check(state, analysis, guides, capabilities):
    if guides is None:
        return None
    available = {item.name: item for item in _available(state, capabilities)}
    window = {"window_start": state.scope.request.window_start.isoformat(),
              "window_end": state.scope.request.window_end.isoformat()}
    for guide in guides.match(state.scope, capabilities):
        current = state.guide_progress.get(guide.guide_id)
        if current in {None, "complete", "unavailable", "blocked"}:
            continue
        try:
            loaded = guides.load(guide.guide_id, guide.version)
        except GuideUnavailable:
            continue
        step = next((item for item in loaded.steps if item.step_id == current), None)
        if step is None or not set(step.required_capabilities) <= available.keys():
            continue
        actions = []
        if step.completion_rule == "linked_comparison" and "trace_pairs" in available:
            actions = [ToolAction(name="query_trace_pairs", arguments={"caller": caller,
                "callee": callee, "phase": "both", **window}) for caller, callee in analysis.related_links]
        elif step.completion_rule == "observation":
            actions = [ToolAction(name=available[name].tool_name, arguments={
                "service": state.scope.request.alert_service, **window}) for name in step.required_capabilities
                if available[name].tool_name in {"query_metrics", "query_traces", "search_logs", "get_db_diagnostics"}]
        for action in actions:
            if action_scope_error(action, state.scope, capabilities) is not None:
                continue
            key = semantic_query_key(action, capabilities.version, state.scope)
            if any(check.check_key == key for check in state.checks):
                continue
            return ScheduledCheck(action, step.instruction, "specialist", "guide_step",
                guide_id=guide.guide_id, step_id=step.step_id)
    return None


def propose_next_check(state: InvestigationState, analysis: EvidenceAnalysis,
                       guides: GuideCatalog | None, capabilities: CapabilityCatalog,
                       model_action: ToolAction | None) -> ScheduledCheck | StopDecision:
    """Select a relevant, bounded next check from observed gaps and trusted scope."""
    gaps = analysis.gaps
    citations = [gap for gap in gaps if gap.kind == "citation_missing" and gap.evidence_refs]
    if citations:
        gap = citations[0]
        return ScheduledCheck(ToolAction(name="read_evidence",
            arguments={"evidence_id": gap.evidence_refs[0]}), gap.detail,
            state.activity, "citation_missing", gap.claim_id)

    contradictions = [gap for gap in gaps if gap.kind == "contradiction"]
    relevant_gap = (contradictions or [gap for gap in gaps if gap.kind not in
                    {"capability_unavailable", "policy_not_applicable"}])
    relevant_gap = relevant_gap[0] if relevant_gap else None
    if model_action is not None:
        error = action_scope_error(model_action, state.scope, capabilities)
        if error is not None:
            return StopDecision(error, tuple(gap.detail for gap in gaps))
        if relevant_gap is None:
            return StopDecision("undeclared_relevance")
        if model_action.name == "read_evidence":
            referenced = {ref for gap in analysis.gaps for ref in gap.evidence_refs}
            referenced.update(ref for group in analysis.groups for ref in group.evidence_refs)
            referenced.update(item.evidence_id for item in analysis.requirements)
            if model_action.arguments["evidence_id"] not in referenced:
                return StopDecision("undeclared_relevance", tuple(gap.detail for gap in gaps))
        related = {state.scope.request.alert_service, *analysis.related_entities}
        for claim in state.active_claims:
            supported = {ref for group in analysis.groups
                         if group.claim_id == claim.claim_id and group.role == "support"
                         for ref in group.evidence_refs}
            if supported.intersection(claim.candidate.supporting_evidence_ids):
                related.add(claim.candidate.root_cause_entity)
            for edge in claim.candidate.propagation_edges:
                if supported.intersection(edge.evidence_ids):
                    related.update((edge.source, edge.target))
        targets = ([model_action.arguments.get("caller"), model_action.arguments.get("callee")]
                   if model_action.name == "query_trace_pairs" else [model_action.arguments.get("service")])
        if any(isinstance(target, str) and target not in related for target in targets):
            return StopDecision("undeclared_relevance", tuple(gap.detail for gap in gaps))
        key = semantic_query_key(model_action, capabilities.version, state.scope)
        consecutive = 0
        for check in reversed(state.checks):
            if check.check_key != key or check.gain:
                break
            consecutive += 1
        if consecutive >= 2:
            return StopDecision("no_gain_branch_limit", tuple(gap.detail for gap in gaps))
        activity = ("cross_domain" if contradictions and
                    (state.activity == "specialist" or
                     (state.activity == "triage" and state.active_claims))
                    else state.activity)
        guide_check = _guide_check(state, analysis, guides, capabilities)
        bound = guide_check if guide_check is not None and guide_check.action == model_action else None
        return ScheduledCheck(model_action, relevant_gap.detail, activity,
            relevant_gap.kind, relevant_gap.claim_id,
            guide_id=bound.guide_id if bound else None, step_id=bound.step_id if bound else None)

    guide_check = _guide_check(state, analysis, guides, capabilities)
    if guide_check is not None:
        return guide_check
    if guides is not None and len(state.guide_progress) < 2:
        for guide in guides.match(state.scope, capabilities):
            if guide.guide_id not in state.guide_progress:
                return ScheduledCheck(ToolAction(name="load_investigation_guide",
                    arguments={"guide_id": guide.guide_id, "version": guide.version}),
                    f"load reviewed guide {guide.guide_id}", "specialist",
                    "guide_match", guide_id=guide.guide_id)
    if not gaps:
        for action in choose_triage_checks(state, capabilities):
            key = semantic_query_key(action, capabilities.version, state.scope)
            if not any(check.check_key == key for check in state.checks):
                return ScheduledCheck(action, "inspect authorized alert telemetry",
                                      "triage", "triage")
    return StopDecision("no_relevant_check", tuple(gap.detail for gap in gaps))
