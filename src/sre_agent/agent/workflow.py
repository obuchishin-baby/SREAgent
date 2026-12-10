"""Bounded first checks from trusted runtime capabilities."""

from sre_agent.domain.investigation import AnalysisGap, CapabilityCatalog, InvestigationState
from sre_agent.domain.ports import ToolAction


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
