from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from time import monotonic

from sre_agent.domain.models import (Candidate, FinalReport, InvestigationLimit, RunContext, RunStatus,
                                     TimeWindow, ToolResult, ToolStatus)
from sre_agent.domain.investigation import (AnalysisGap, CapabilityCatalog, CheckRecord, ClaimRef, ContextBlocked,
                                            EvidenceAnalysis, InvestigationState, ProtectionRequirement)
from sre_agent.domain.ports import GenerationPort, ToolAction
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry
from sre_agent.tools.read_evidence import EvidenceReadResult
from sre_agent.knowledge.guides import GuideCatalog

from .budget import BudgetStop, RunBudget
from .context import (ContextLimit, build_context, build_protected_context, encode, estimate_token_components,
                      estimate_tokens, visible_evidence_ids)
from .evidence_analysis import POLICY_VERSION, analyze
from .model import ModelAttempt, ModelError, ModelProtocolError, RepairingModel
from .strategies import DynamicStrategy, FixedStrategy
from .trace_followup import trace_followup
from .trace_groups import assemble_trace_groups
from .workflow import (ScheduledCheck, StopDecision, action_scope_error,
                       propose_next_check, semantic_query_key)


def _has_new_evidence_information(previous: tuple[ToolResult, ...], current: ToolResult) -> bool:
    """Ignore receipt identity while retaining a real improvement in scoped coverage."""
    seen = {ref for result in previous for ref in result.evidence_ids}
    if set(current.evidence_ids) - seen:
        return True
    if current.status != ToolStatus.OK or not current.evidence_ids:
        return False
    for ref in current.evidence_ids:
        earlier = [result for result in previous if ref in result.evidence_ids]
        if not earlier:
            return True
        if isinstance(current, EvidenceReadResult):
            reads = [result for result in earlier if isinstance(result, EvidenceReadResult)]
            seen_fields = {path for result in reads for path in result.actual_field_paths}
            if set(current.actual_field_paths) - seen_fields:
                return True
            if current.actual_text_range and not any(
                result.actual_text_range is not None
                and result.actual_text_range[0] <= current.actual_text_range[0]
                and current.actual_text_range[1] <= result.actual_text_range[1]
                for result in reads
            ):
                return True
        if (not current.truncated and all(result.truncated for result in earlier)) or (
                not current.source_sampled and all(result.source_sampled for result in earlier)):
            return True
        if current.coverage is not None and current.coverage.window is not None:
            covered = current.coverage.window
            if all(result.coverage is None or result.coverage.window is None
                   or result.coverage.window.start > covered.start
                   or result.coverage.window.end < covered.end for result in earlier):
                return True
    return False


class Phase(StrEnum):
    PLAN = "PLAN"
    COLLECT = "COLLECT"
    VERIFY = "VERIFY"
    REPORT = "REPORT"


@dataclass(frozen=True)
class InvestigationEvent:
    phase: Phase
    kind: str
    hypotheses: tuple[Candidate, ...] = ()
    next_check: ToolAction | None = None
    purpose: str | None = None
    result: ToolResult | None = None
    stop_reason: str | None = None
    review: dict | None = None
    visible_evidence_ids: tuple[str, ...] = ()
    input_digest: str | None = None
    model_attempt_index: int | None = None
    input_estimate_components: dict[str, int] | None = None
    request_id: str | None = None
    payload_digest: str | None = None
    input_payload: dict | None = None
    context_manifest: dict | None = None
    analysis_revision: dict | None = None
    estimator_version: str | None = None
    provider_usage: dict | None = None
    usage_source: str | None = None
    context_omitted: tuple[str, ...] = ()
    source_sampled: tuple[str, ...] = ()
    tool_truncated: tuple[str, ...] = ()


@dataclass(frozen=True)
class InvestigationOutcome:
    status: RunStatus
    stop_reason: str
    raw_candidate: Candidate | None
    final_report: FinalReport | None
    events: tuple[InvestigationEvent, ...]
    model_attempts: tuple[ModelAttempt, ...]


Publisher = Callable[[RunContext, tuple[Candidate, ...], tuple[ToolResult, ...], str], FinalReport]


class InvestigationRunner:
    def __init__(
        self, context: RunContext, tools: ToolRegistry, model: GenerationPort, publish: Publisher, *,
        clock=monotonic, on_event=None, reviewer=None, record_model_inputs=False,
        protected_context=False, evidence_ledger: EvidenceLedger | None = None,
        workflow_state: InvestigationState | None = None,
        capabilities: CapabilityCatalog | None = None,
        guide_catalog: GuideCatalog | None = None,
        policy_version: str = POLICY_VERSION,
    ):
        self.context = context
        self.tools = tools
        self.model = RepairingModel(model)
        self.publish = publish
        self.clock = clock
        self.on_event = on_event
        self.reviewer = reviewer
        self.record_model_inputs = record_model_inputs
        self.protected_context = protected_context
        self.evidence_ledger = evidence_ledger
        self.workflow_state = workflow_state
        self.capabilities = capabilities
        self.guide_catalog = guide_catalog
        self.policy_version = policy_version
        if workflow_state is not None and (capabilities is None or workflow_state.scope != context):
            raise ValueError("workflow requires trusted capabilities for the same run scope")
        if protected_context and evidence_ledger is None:
            raise ValueError("protected context requires an evidence ledger")
        self.pending_deliveries: list[ProtectionRequirement] = []
        self.review_feedback = None
        self.phase: Phase | None = None
        self.budget: RunBudget | None = None
        self.events: list[InvestigationEvent] = []
        self.candidates: list[Candidate] = []
        self.results: list[ToolResult] = []
        self.workflow_stop_reason: str | None = None
        self._last_workflow_state: dict | None = None

    def run(self, strategy: FixedStrategy | DynamicStrategy, *, started_at=None) -> InvestigationOutcome:
        if self.budget is not None:
            raise RuntimeError("an investigation runner can only be run once")
        self.budget = RunBudget(self.context.budget, clock=self.clock, started_at=started_at)
        self._phase(Phase.PLAN)
        try:
            if self.workflow_state is not None:
                self._business_dynamic()
            elif isinstance(strategy, FixedStrategy):
                self._fixed(strategy)
            else:
                if strategy.initial_check is not None:
                    if strategy.initial_check.name == "rank_metrics":
                        self._collect(strategy.initial_check, "rank authorized service metrics")
                        ranking = self.results[-1]
                        if ranking.records:
                            lead = ranking.records[0]
                            window = self.context.request
                            midpoint = window.window_start + (window.window_end - window.window_start) / 2
                            self._collect(ToolAction(name="query_metrics", arguments={
                                "service": lead.entity, "signal": lead.content["signal"],
                                **({"dimensions": lead.content["dimensions"]} if lead.content.get("dimensions") else {}),
                                "window_start": midpoint.isoformat(), "window_end": window.window_end.isoformat(),
                            }), "verify the leading metric in the incident window")
                            if strategy.coverage:
                                self._check_next_candidate(ranking.records, midpoint)
                                self._collect(ToolAction(name="inspect_trace_changes", arguments={
                                    "service": lead.entity,
                                }), "compare linked baseline and incident spans before attributing the leading anomaly")
                            if strategy.followup:
                                self._check_secondary_metric(lead, midpoint)
                                if not strategy.dependencies or not self._check_dependency(ranking.records):
                                    self._follow_ranked_latency(ranking.records, midpoint)
                    else:
                        self._collect(strategy.initial_check, "consult scoped advisory knowledge")
                self._dynamic()
        except (BudgetStop, ContextLimit) as stop:
            reason = str(stop)
        except ModelError as error:
            assert self.phase is not None
            self._emit(InvestigationEvent(self.phase, "stop", stop_reason=error.status))
            return self._outcome(RunStatus.FAILED, error.status, None)
        else:
            reason = self.workflow_stop_reason or "candidate_ready"
        self._phase(Phase.REPORT)
        self._emit(InvestigationEvent(Phase.REPORT, "stop", stop_reason=reason))
        if not self.budget.finalization_left():
            return self._outcome(RunStatus.FAILED, "finalization_deadline", None)
        report = self.publish(self.context, tuple(self.candidates), tuple(self.results), reason)
        if self.workflow_state is not None and self.workflow_state.deferred_claims:
            detail = "Deferred claims remain uncompleted: " + ", ".join(
                claim.claim_id for claim in self.workflow_state.deferred_claims)
            limits = report.investigation_limits
            report = report.model_copy(update={
                "investigation_limits": (*(limits if isinstance(limits, tuple) else ()),
                    InvestigationLimit(kind="uncompleted_scope", detail=detail)),
                "unresolved_issues": (*report.unresolved_issues, detail)})
        if not self.budget.finalization_left():
            return self._outcome(RunStatus.FAILED, "finalization_deadline", None)
        return self._outcome(RunStatus.COMPLETED, reason, report)

    def _business_dynamic(self) -> None:
        """Share one runner and budget across bounded triage and model investigation."""
        if self.evidence_ledger is None:
            raise ValueError("business workflow requires an evidence ledger")
        empty = analyze(self.context, (), self.evidence_ledger, policy_version=self.policy_version)
        for _ in range(5):  # at most two guides and three telemetry checks
            decision = self.route_next(empty, self.guide_catalog, None)
            if isinstance(decision, StopDecision):
                if decision.reason in {"tool_attempt_limit", "final_reserve"}:
                    self.workflow_stop_reason = decision.reason
                break
        self._dynamic()

    def _check_next_candidate(self, ranking, midpoint):
        inspected = {
            event.next_check.arguments.get("service") for event in self.events
            if event.next_check and event.next_check.name in {"query_metrics", "query_traces", "search_logs"}
            and event.result and event.result.status == ToolStatus.OK and event.result.records
        }
        for record in ranking[1:]:
            if record.entity not in self.context.allowed_services or record.entity in inspected:
                continue
            check = ToolAction(name="query_metrics", arguments={
                "service": record.entity, "signal": record.content["signal"],
                **({"dimensions": record.content["dimensions"]} if record.content.get("dimensions") else {}),
                "window_start": midpoint.isoformat(),
                "window_end": self.context.request.window_end.isoformat(),
            })
            purpose = "compare the next unverified candidate before deepening the leading hypothesis"
            if not self._tools_left():
                self._emit(InvestigationEvent(Phase.COLLECT, "pending", next_check=check, purpose=purpose))
            self._collect(check, purpose)
            return

    def _check_dependency(self, ranking):
        self._collect(ToolAction(name="get_dependencies", arguments={"service": ranking[0].entity}),
                      "discover authorized dependencies of the leading candidate")
        ranked = {r.entity for r in ranking}
        for record in self.results[-1].records:
            if record.entity not in ranked and (record.content["after_count"] or record.content["before_count"]):
                request = self.context.request
                check = ToolAction(name="query_traces", arguments={
                    "service": record.entity, "window_start": request.window_start.isoformat(),
                    "window_end": request.window_end.isoformat(),
                })
                purpose = "inspect a downstream service outside the initial ranking"
                if not self._tools_left():
                    self._emit(InvestigationEvent(Phase.COLLECT,"pending",next_check=check,purpose=purpose))
                self._collect(check,purpose)
                return True
        return False

    def _check_secondary_metric(self, lead, midpoint):
        self._collect(ToolAction(name="inspect_metric_changes", arguments={"service": lead.entity}),
                      "compare other signals at the leading service against their baselines")
        for record in self.results[-1].records:
            signal = record.content["signal"]
            same_series = (signal == lead.content["signal"]
                           and record.content.get("dimensions", {}) == lead.content.get("dimensions", {}))
            if not same_series and record.content["change_status"] in {"changed", "rose_from_zero"}:
                self._collect(ToolAction(name="query_metrics", arguments={
                    "service": lead.entity, "signal": signal, "window_start": midpoint.isoformat(),
                    "window_end": self.context.request.window_end.isoformat(),
                    **({"dimensions": record.content["dimensions"]} if record.content.get("dimensions") else {}),
                }), "verify the secondary metric in the incident window")
                break

    def _follow_ranked_latency(self, records, midpoint):
        if len(records) < 2 or not all(r.content["signal"].startswith("latency") for r in records[:2]):
            return
        request = self.context.request
        observations = []
        for start, end in ((request.window_start, midpoint), (midpoint, request.window_end)):
            pair = []
            for record in records[:2]:
                self._collect(ToolAction(name="query_traces", arguments={
                    "service": record.entity, "window_start": start.isoformat(), "window_end": end.isoformat(),
                }), "compare linked caller and child spans across the alert")
                pair.append(self.results[-1])
            observations.append(pair)
        choice = trace_followup(*observations)
        if choice:
            target, purpose = choice
        elif len(records) > 2:
            target = records[2].entity
            purpose = "trace comparison inconclusive; inspect the third ranked service"
        else:
            return
        metric = next(r for r in records if r.entity == target)
        check = ToolAction(name="query_metrics", arguments={
            "service": target, "signal": metric.content["signal"],
            "window_start": midpoint.isoformat(), "window_end": request.window_end.isoformat(),
            **({"dimensions": metric.content["dimensions"]} if metric.content.get("dimensions") else {}),
        })
        if not self._tools_left():
            self._emit(InvestigationEvent(Phase.COLLECT, "pending", next_check=check, purpose=purpose))
        self._collect(check, purpose)

    def _fixed(self, strategy: FixedStrategy) -> None:
        for check in strategy.checks(self.context):
            self._collect(check, "fixed diagnostic check")
        self._phase(Phase.VERIFY)
        final = self._generate(allow_tools=False)
        if not isinstance(final, Candidate):
            raise ModelProtocolError("final judgment must be a candidate")
        self._remember(final)

    def _dynamic(self) -> None:
        while not self.candidates:
            if not self._can_recheck():
                self._finish_candidate()
                return
            output = self._dynamic_output(allow_tools=True)
            if output is None:
                return
            if isinstance(output, ToolAction):
                if self._collect_proposed(output, "inspect the current incident"):
                    self._finish_candidate()
                    return
            else:
                self._remember(output)
        if self.reviewer is not None:
            if self._review_candidate():
                return
        while True:
            self._phase(Phase.VERIFY)
            purpose = next(iter(self.candidates[-1].gaps), None)
            output = self._dynamic_output(allow_tools=purpose is not None and self._can_recheck())
            if output is None:
                return
            if isinstance(output, Candidate):
                self._remember(output)
                return
            if purpose is None:
                raise ModelProtocolError("verification tool call needs a gap")
            if self._collect_proposed(output, purpose):
                self._finish_candidate()
                return

    def _collect_proposed(self, action: ToolAction, purpose: str) -> bool:
        if self.workflow_state is None:
            return self._collect(action, purpose)
        claims = self.workflow_state.active_claims
        analysis = analyze(self.context, claims, self.evidence_ledger,
                           policy_version=self.policy_version)
        if not analysis.gaps:
            service = action.arguments.get("service")
            observed_entities = {record.entity for result in self.results
                                 for record in result.records}
            if service == self.context.request.alert_service or service in observed_entities:
                gap = AnalysisGap(claim_id=claims[-1].claim_id if claims else "triage",
                    kind="coverage_unknown", detail=purpose)
                analysis = analysis.model_copy(update={"gaps": (gap,)})
        return isinstance(self.route_next(analysis, self.guide_catalog, action), StopDecision)

    def _dynamic_output(self, *, allow_tools: bool) -> ToolAction | Candidate | None:
        try:
            return self._generate(allow_tools=allow_tools)
        except ContextLimit:
            if not allow_tools:
                raise
            self._emit(InvestigationEvent(self.phase or Phase.COLLECT, "finalize",
                                          stop_reason="collection_context_limit"))
            self._finish_candidate()
            return None
        except ModelProtocolError as error:
            if not allow_tools or error.issue != "multiple_tool_calls":
                raise
        self._finish_candidate()
        return None

    def _finish_candidate(self) -> None:
        self._phase(Phase.VERIFY)
        output = self._generate(allow_tools=False)
        if not isinstance(output, Candidate):
            raise ModelProtocolError("final judgment must be a candidate")
        self._remember(output)
        if self.reviewer is not None:
            self._review_candidate()

    def _review_candidate(self) -> bool:
        """At most three distinct useful checks, inside the existing run budget."""
        self._phase(Phase.VERIFY)
        feedback = self._candidate_review_feedback()
        self._emit(InvestigationEvent(Phase.VERIFY, 'evidence_review', purpose='initial', review=feedback))
        if feedback['status'] == 'not_applicable':
            return False
        if feedback['status'] == 'supported' and self.candidates[-1].status == 'supported':
            return True
        self.review_feedback = feedback
        try:
            self._ensure_time()
            assert self.budget is not None
            self.budget.available_model_tokens(self.model.attempts)
            checks = 0
            while True:
                allow_tools = checks < 3 and self.review_feedback['status'] != 'supported' and self._can_recheck()
                try:
                    output = self._generate(allow_tools=allow_tools)
                except ContextLimit:
                    if not allow_tools:
                        raise
                    output = self._generate(allow_tools=False)
                if isinstance(output, Candidate):
                    break
                before = tuple(self.results)
                stopped = self._collect_proposed(output, 'resolve the decisive evidence review gap')
                checks += 1
                if stopped or len(self.results) == len(before) or not _has_new_evidence_information(before, self.results[-1]):
                    checks = 3  # An ineffective repeated check cannot start another collection cycle.
                self._phase(Phase.VERIFY)
                self.review_feedback = self._candidate_review_feedback()
                self._emit(InvestigationEvent(Phase.VERIFY, 'evidence_review', purpose='after_check',
                                              review=self.review_feedback))
            if not isinstance(output, Candidate):
                raise ModelProtocolError('review final judgment must be a candidate')
            self._remember(output)
        except (BudgetStop, ContextLimit) as stop:
            self._emit(InvestigationEvent(Phase.VERIFY, 'review_skipped', stop_reason=str(stop)))
            raise
        final = self._candidate_review_feedback()
        self._emit(InvestigationEvent(Phase.VERIFY, 'evidence_review', purpose='final', review=final))
        return True

    def _candidate_review_feedback(self):
        from .review import refine_review
        feedback = self.reviewer(self.context, self.candidates[-1], tuple(self.results))
        history = [{'check': {'name': event.next_check.name, 'arguments': event.next_check.arguments},
                    'status': event.result.status.value} for event in self.events
                   if event.next_check is not None and event.result is not None]
        return refine_review(self.context, self.candidates[-1], feedback, self.results, history)

    def _generate(self, *, allow_tools: bool) -> ToolAction | Candidate:
        self._ensure_time()
        assert self.budget is not None
        attempts = self.model.attempts
        try:
            remaining = self.budget.available_model_tokens(attempts)
        except BudgetStop as stop:
            self._delivery_unsatisfied(str(stop))
            raise
        if remaining <= 0:
            self._delivery_unsatisfied("model_token_limit")
            raise BudgetStop("model_token_limit")
        schemas = self.tools.schemas() if allow_tools else []
        package = None
        if self.protected_context:
            claims = (self.workflow_state.active_claims if self.workflow_state is not None else
                ((ClaimRef(claim_id="runtime-candidate", revision=len(self.candidates),
                           candidate=self.candidates[-1]),) if self.candidates else ()))
            analysis = analyze(self.context, claims, self.evidence_ledger, policy_version=self.policy_version)
            state = (self.workflow_state.model_copy(update={
                "active_claims": claims, "pending_deliveries": tuple(self.pending_deliveries)})
                if self.workflow_state is not None else InvestigationState(scope=self.context,
                    activity="specialist" if claims else "triage", active_claims=claims,
                    pending_deliveries=tuple(self.pending_deliveries), budget_ref=self.context.run_id))
            triage_requirements = self._triage_requirements() if self.workflow_state is not None and not claims else ()
            guides = tuple(result.guide for result in self.results
                           if getattr(result, "guide", None) is not None)
            package = build_protected_context(state, analysis, self.evidence_ledger,
                (*analysis.requirements, *triage_requirements, *self.pending_deliveries), schemas=schemas,
                limit=min(self.context.budget.input_tokens, remaining - 1), guides=guides)
            if (isinstance(package, ContextBlocked) and package.reason == "context_limit"
                    and len(claims) > 1):
                # Keep the latest judgment in focus. Deferral changes neither evidence nor budget.
                deferred = (*state.deferred_claims, *claims[:-1])
                state = state.model_copy(update={"active_claims": claims[-1:],
                    "deferred_claims": tuple({claim.claim_id: claim for claim in deferred}.values())})
                self.workflow_state = state
                self._emit(InvestigationEvent(self.phase or Phase.VERIFY, "context_scope_narrowed",
                    stop_reason="context_limit", review={
                        "active_claim_ids": [claim.claim_id for claim in state.active_claims],
                        "deferred_claim_ids": [claim.claim_id for claim in state.deferred_claims]}))
                analysis = analyze(self.context, state.active_claims, self.evidence_ledger,
                                   policy_version=self.policy_version)
                package = build_protected_context(state, analysis, self.evidence_ledger,
                    (*analysis.requirements, *self.pending_deliveries), schemas=schemas,
                    limit=min(self.context.budget.input_tokens, remaining - 1), guides=guides)
            if isinstance(package, ContextBlocked):
                self._emit(InvestigationEvent(self.phase or Phase.VERIFY, "context_blocked",
                    stop_reason="context_protection_unsatisfied", review=package.model_dump(mode="json")))
                self._delivery_unsatisfied("context_protection_unsatisfied")
                raise ContextLimit("context_protection_unsatisfied")
            if self.workflow_state is not None:
                self.workflow_state = state.model_copy(update={"analysis_ref": analysis.revision})
            messages = package.messages
        else:
            messages = build_context(
                self.context, self.phase or Phase.PLAN, self.candidates, self.results, schemas,
                limit=min(self.context.budget.input_tokens, remaining - 1),
                checked_queries=self._checked_queries(),
                evidence_review=self.review_feedback,
            )
        dispatched = []
        def on_dispatch(prompt, definitions):
            request_id = f"{self.context.run_id}:model:{len(self.model.attempts) + 1}"
            dispatched.append(request_id)
            wire_messages, wire_schemas = self.model.wire_input(prompt, definitions)
            digest = sha256(encode([wire_messages, wire_schemas]).encode()).hexdigest()
            manifest = (package.manifest.model_copy(update={"request_id": request_id,
                "payload_digest": digest}) if package is not None else None)
            omitted = manifest.omitted if manifest is not None else ()
            self._emit(InvestigationEvent(
                self.phase or Phase.PLAN, "model_input",
                visible_evidence_ids=(tuple(dict.fromkeys(item.evidence_id for item in manifest.delivered))
                                      if manifest is not None else visible_evidence_ids(prompt)),
                input_digest=digest, request_id=request_id if manifest is not None else None,
                payload_digest=digest if manifest is not None else None,
                input_payload={"messages": list(wire_messages), "schemas": list(wire_schemas)} if manifest else None,
                context_manifest=manifest.model_dump(mode="json") if manifest else None,
                analysis_revision=manifest.analysis_revision.model_dump(mode="json") if manifest else None,
                estimator_version=manifest.estimator_version if manifest else None,
                context_omitted=tuple(item.evidence_id for item in omitted
                                      if item.reason == "context_omitted"),
                source_sampled=tuple(item.evidence_id for item in omitted
                                     if item.reason == "source_sampled"),
                tool_truncated=tuple(item.evidence_id for item in omitted
                                     if item.reason == "tool_truncated"),
                model_attempt_index=len(self.model.attempts),
                input_estimate_components=estimate_token_components(
                    prompt, definitions,
                    propagation=self.context.software_version.startswith("ops-lite-")),
            ))

        def record_failed_requests():
            for request_id, attempt in zip(dispatched, self.model.attempts[len(attempts):]):
                if attempt.status != "ok":
                    self._emit(InvestigationEvent(self.phase or Phase.PLAN, "model_failure",
                        request_id=request_id, stop_reason=attempt.status))
                    self._emit(InvestigationEvent(self.phase or Phase.PLAN, "model_usage",
                        request_id=request_id,
                        provider_usage=attempt.usage.model_dump(mode="json") if attempt.usage else None,
                        usage_source=attempt.usage_source))

        try:
            result = self.model.generate(
            messages, schemas, remaining,
            request_slots=self.budget.remaining_requests(attempts) - int(allow_tools),
            authorize=lambda prompt, definitions: self.budget.allow_model(
                self.model.attempts, input_size=estimate_tokens(prompt, definitions,
                    propagation=self.context.software_version.startswith("ops-lite-")),
                reserve_final=allow_tools,
            ),
            on_dispatch=on_dispatch if self.record_model_inputs else None,
            )
        except BudgetStop as stop:
            self._delivery_unsatisfied(str(stop))
            raise
        except ModelError as error:
            record_failed_requests()
            self._delivery_unsatisfied(error.status)
            raise
        record_failed_requests()
        if package is not None and dispatched:
            self._emit(InvestigationEvent(self.phase or Phase.PLAN, "model_usage",
                request_id=dispatched[-1],
                provider_usage=result.usage.model_dump(mode="json") if result.usage else None,
                usage_source=result.usage_source))
        if package is not None:
            def delivered(requirement):
                return any(item.evidence_id == requirement.evidence_id
                    and item.atomic_group_id == requirement.atomic_group_id
                    and item.content_digest == requirement.content_digest
                    and set(requirement.required_fields) <= set(item.required_fields)
                    and item.text_range == requirement.text_range
                    for item in package.manifest.delivered)
            self.pending_deliveries = [requirement for requirement in self.pending_deliveries
                                       if not delivered(requirement)]
            if self.workflow_state is not None:
                self.workflow_state = self.workflow_state.model_copy(update={
                    "pending_deliveries": tuple(self.pending_deliveries)})
        self._ensure_time()
        if not allow_tools and isinstance(result.output, ToolAction):
            raise ModelProtocolError("model returned a tool call during candidate-only generation")
        return result.output

    def _triage_requirements(self) -> tuple[ProtectionRequirement, ...]:
        """Deliver a few cited initial observations before a candidate exists."""
        requirements = []
        seen = set()
        for result in reversed(self.results):
            if result.status != ToolStatus.OK:
                continue
            for ref in result.evidence_ids:
                if ref in seen:
                    continue
                seen.add(ref)
                record = self.evidence_ledger.read(self.context, ref)
                if record is None or record.content_digest is None:
                    continue
                fields = ["source_record_id", "entity",
                          "event_time" if record.event_time else "validity"]
                for key in ("signal", "operation", "status", "status_code", "duration_ms",
                            "caller", "callee", "source_record_ids", "before_count", "after_count"):
                    if key in record.content:
                        fields.append(f"content.{key}")
                receipts = tuple(item.receipt_id for item in
                                 self.evidence_ledger.receipts_for(self.context, ref))
                requirements.append(ProtectionRequirement(evidence_id=ref,
                    required_fields=tuple(fields), receipt_refs=receipts,
                    atomic_group_id=f"triage:{ref}", content_digest=record.content_digest))
                break
            if len(requirements) >= 3:
                break
        return tuple(requirements)

    def _guide_cursor(self, guide, start: int, check: ToolAction) -> str:
        available = {item.name for item in self.capabilities.capabilities}
        for step in guide.steps[start:]:
            if set(step.required_capabilities) <= available:
                if step.completion_rule == "advisory":
                    self._emit(InvestigationEvent(Phase.COLLECT, "guide_step_advisory",
                        next_check=check, purpose=step.step_id, stop_reason="requires_distinguishing_evidence"))
                return step.step_id
            self._emit(InvestigationEvent(Phase.COLLECT,
                "guide_step_skipped" if step.optional else "guide_step_blocked",
                next_check=check, purpose=step.step_id, stop_reason="capability_unavailable"))
            if not step.optional:
                return "blocked"
        return "complete"

    def _guide_check_satisfied(self, step, check, result):
        window = TimeWindow(start=self.context.request.window_start, end=self.context.request.window_end)
        if result.truncated or result.source_sampled or result.query_window != window:
            return False
        if step.completion_rule == "observation":
            return (check.arguments.get("service") == self.context.request.alert_service
                    and any(record.entity == self.context.request.alert_service for record in result.records))
        if step.completion_rule == "linked_comparison" and check.name == "query_trace_pairs":
            if check.arguments.get("phase", "both") != "both":
                return False
            assembly = assemble_trace_groups(self.context, self.evidence_ledger, self.results,
                caller=check.arguments["caller"], callee=check.arguments["callee"], explicit_phases=True)
            return not assembly.ambiguous_refs and any(group.complete and all(
                ref in result.evidence_ids and self.evidence_ledger.has_complete_query(self.context, ref, window)
                for refs in group.roles.values() for ref in refs) for group in assembly.groups)
        return False

    def _collect(self, check: ToolAction, purpose: str, *, scheduled_check: ScheduledCheck | None = None) -> bool:
        self._ensure_time()
        if self.workflow_state is not None:
            advertised = {item["function"]["name"] for item in self.tools.schemas()}
            special = {"read_evidence", "load_investigation_guide"}
            error = ("tool_unavailable" if check.name not in advertised else
                     "undeclared_relevance" if not purpose.strip() else
                     action_scope_error(check, self.context, self.capabilities,
                                        special_tools=special))
            if error is None and check.name in self.tools._definitions:
                try:
                    self.tools._definitions[check.name][1].model_validate(check.arguments)
                except ValueError:
                    error = "invalid_tool_arguments"
            if error is not None:
                self._emit(InvestigationEvent(self.phase or Phase.COLLECT, "check_rejected",
                    next_check=check, purpose=purpose, stop_reason=error))
                return True
        if check.name == "read_evidence" and any(
            event.next_check == check and event.result is not None and event.result.status == ToolStatus.OK
            for event in self.events
        ):
            return True
        if not self._tools_left():
            raise BudgetStop("tool_attempt_limit")
        self._phase(Phase.COLLECT)
        result = self.tools.dispatch(check.name, check.arguments)
        repeated_without_evidence = result.status in {ToolStatus.EMPTY, ToolStatus.UNAVAILABLE} and any(
            event.next_check == check and event.result is not None and event.result.status == result.status
            for event in self.events
        )
        gain = _has_new_evidence_information(tuple(self.results), result)
        self.results.append(result)
        if self.workflow_state is not None:
            check_record = CheckRecord(check_key=semantic_query_key(
                check, self.capabilities.version, self.context), purpose=purpose,
                status=result.status.value, gain=gain)
            progress = dict(self.workflow_state.guide_progress)
            guide = getattr(result, "guide", None)
            if check.name == "load_investigation_guide" and guide is not None:
                progress[guide.guide_id] = self._guide_cursor(guide, 0, check)
                self._emit(InvestigationEvent(Phase.COLLECT, "guide_switch",
                    next_check=check, purpose=guide.guide_id))
            elif check.name == "load_investigation_guide":
                failed_id = check.arguments.get("guide_id")
                if isinstance(failed_id, str) and (failed_id in progress or len(progress) < 2):
                    progress[failed_id] = "unavailable"
                self._emit(InvestigationEvent(Phase.COLLECT, "guide_skip",
                    next_check=check, purpose=purpose, stop_reason=result.error))
            elif scheduled_check is not None and scheduled_check.guide_id is not None:
                loaded = next((getattr(previous, "guide", None) for previous in self.results[:-1]
                    if getattr(previous, "guide", None) is not None
                    and previous.guide.guide_id == scheduled_check.guide_id), None)
                current = progress.get(scheduled_check.guide_id)
                step = next((step for step in loaded.steps if step.step_id == current), None) if loaded else None
                if (step is not None and scheduled_check.step_id == current and scheduled_check.action == check):
                    satisfied = result.status == ToolStatus.OK and self._guide_check_satisfied(step, check, result)
                    if satisfied:
                        steps = [item.step_id for item in loaded.steps]
                        progress[loaded.guide_id] = self._guide_cursor(loaded, steps.index(current) + 1, check)
                    self._emit(InvestigationEvent(Phase.COLLECT,
                        "guide_step_advanced" if satisfied else "guide_step_incomplete",
                        next_check=check, purpose=current,
                        stop_reason=None if satisfied else "evidence_conditions_unmet"))
            self.workflow_state = self.workflow_state.model_copy(update={
                "checks": (*self.workflow_state.checks, check_record), "guide_progress": progress})
        if self.protected_context and check.name == "read_evidence" and isinstance(result, EvidenceReadResult):
            self._queue_read_delivery(result)
        self._emit(InvestigationEvent(
            Phase.COLLECT, "check", next_check=check, purpose=purpose, result=result,
        ))
        return repeated_without_evidence

    def route_next(self, analysis: EvidenceAnalysis, guides: GuideCatalog | None,
                   model_action: ToolAction | None) -> ScheduledCheck | StopDecision:
        """Apply one scheduler decision with this runner's shared budget and events."""
        if self.workflow_state is None or self.capabilities is None or self.budget is None:
            raise RuntimeError("workflow routing requires a started trusted run")
        decision = propose_next_check(self.workflow_state, analysis, guides,
                                      self.capabilities, model_action)
        if isinstance(decision, StopDecision):
            self._emit(InvestigationEvent(self.phase or Phase.COLLECT, "route_stop",
                stop_reason=decision.reason))
            return decision
        if not self._can_recheck():
            reason = "tool_attempt_limit" if not self._tools_left() else "final_reserve"
            stopped = StopDecision(reason, tuple(gap.detail for gap in analysis.gaps))
            self._emit(InvestigationEvent(self.phase or Phase.COLLECT, "route_stop",
                stop_reason=stopped.reason))
            return stopped
        self._emit(InvestigationEvent(self.phase or Phase.COLLECT, "route",
            next_check=decision.action, purpose=decision.purpose,
            review={"reason": decision.reason, "activity": decision.activity,
                    "claim_id": decision.claim_id, "guide_id": decision.guide_id, "step_id": decision.step_id}))
        self.workflow_state = self.workflow_state.model_copy(update={"activity": decision.activity})
        self._collect(decision.action, decision.purpose, scheduled_check=decision)
        if decision.reason == "contradiction":
            progress = dict(self.workflow_state.guide_progress)
            for result in self.results:
                guide = getattr(result, "guide", None)
                if guide is None or guide.guide_id not in progress:
                    continue
                for branch in guide.branches:
                    if any(gap.kind == "contradiction" and
                           (gap.detail.lower() in branch.condition.lower() or
                            branch.condition.lower() in gap.detail.lower())
                           for gap in analysis.gaps):
                        progress[guide.guide_id] = branch.next_step_id
                        self._emit(InvestigationEvent(self.phase or Phase.COLLECT, "guide_branch",
                            next_check=decision.action, purpose=branch.next_step_id))
                        break
            self.workflow_state = self.workflow_state.model_copy(update={"guide_progress": progress})
        return decision

    def _queue_read_delivery(self, result: EvidenceReadResult) -> None:
        if result.status != ToolStatus.OK or not result.evidence_ids:
            return
        ref = result.evidence_ids[0]
        record = self.evidence_ledger.read(self.context, ref)
        if record is None or record.content_digest is None:
            return
        fields = ("source_record_id", "entity", "event_time" if record.event_time else "validity",
                  *(path for path in result.actual_field_paths
                    if result.actual_text_range is None or path not in {"content.message", "content.text"}))
        identity = encode([ref, fields, result.actual_text_range])
        requirement = ProtectionRequirement(evidence_id=ref, required_fields=fields,
            text_range=result.actual_text_range,
            receipt_refs=tuple(receipt.receipt_id for receipt in self.evidence_ledger.receipts_for(self.context, ref)),
            atomic_group_id="reread:" + sha256(identity.encode()).hexdigest()[:16],
            content_digest=record.content_digest)
        if requirement not in self.pending_deliveries:
            self.pending_deliveries.append(requirement)
            if self.workflow_state is not None:
                self.workflow_state = self.workflow_state.model_copy(update={
                    "pending_deliveries": tuple(self.pending_deliveries)})

    def _delivery_unsatisfied(self, reason: str) -> None:
        if self.pending_deliveries:
            self._emit(InvestigationEvent(self.phase or Phase.VERIFY,
                "delivery_unsatisfied", stop_reason=reason))

    def _checked_queries(self) -> list[dict]:
        fields = {"service", "window_start", "window_end", "signal", "event", "query_id", "trace_id", "span_id",
                  "evidence_id"}
        checks = {}
        for event in self.events:
            if event.next_check is None or event.result is None:
                continue
            action = event.next_check
            arguments = {name: (value if len(value) <= 96 else
                         value[:31] + "#" + sha256(value.encode()).hexdigest())
                         for name, value in action.arguments.items()
                         if name in fields and isinstance(value, str)}
            if action.name == "query_metrics" and isinstance(action.arguments.get("dimensions"), dict):
                arguments["dimensions"] = action.arguments["dimensions"]
            if "window_start" in arguments and "window_end" in arguments:
                try:
                    window = TimeWindow.model_validate({
                        "start": arguments["window_start"], "end": arguments["window_end"],
                    }).model_dump(mode="json")
                except ValueError:
                    pass
                else:
                    arguments["window_start"], arguments["window_end"] = window["start"], window["end"]
            entry = {"tool": action.name[:96], "arguments": arguments,
                     "status": event.result.status.value}
            if event.purpose and (event.purpose.startswith("trace comparison") or "linked child growth" in event.purpose):
                entry["reason"] = event.purpose
            count = checks.setdefault(encode(entry), entry | {"count": 0})
            count["count"] += 1
        return list(checks.values())

    def _remember(self, candidate: Candidate) -> None:
        assert self.phase is not None
        self.candidates.append(candidate)
        if self.workflow_state is not None:
            claims = self.workflow_state.active_claims
            # The serial model protocol returns revisions of the focused judgment.
            # Distinct alternatives already have distinct IDs in InvestigationState.
            if claims:
                current = claims[-1]
                claims = (*claims[:-1], current.model_copy(update={
                    "revision": current.revision + 1, "candidate": candidate}))
            else:
                claims = (ClaimRef(claim_id=f"candidate-{len(self.candidates)}", revision=1,
                                   candidate=candidate),)
            self.workflow_state = self.workflow_state.model_copy(update={
                "active_claims": claims})
        self._emit(InvestigationEvent(self.phase, "hypothesis", hypotheses=tuple(self.candidates)))

    def _tools_left(self) -> bool:
        return self.tools.attempts < self.context.budget.tool_attempts

    def _can_recheck(self) -> bool:
        assert self.budget is not None
        return self._tools_left() and self.budget.can_start_action(self.model.attempts)

    def _ensure_time(self) -> None:
        assert self.budget is not None
        self.budget.execution_left()

    def _phase(self, phase: Phase) -> None:
        if phase == Phase.REPORT and self.workflow_state is not None:
            self.workflow_state = self.workflow_state.model_copy(update={"activity": "finalize"})
        if self.phase != phase:
            self.phase = phase
            self._emit(InvestigationEvent(phase, "phase"))

    def _emit(self, event: InvestigationEvent) -> None:
        if self.workflow_state is not None:
            state = self.workflow_state.model_dump(mode="json")
            if state != self._last_workflow_state:
                self._last_workflow_state = state
                snapshot = InvestigationEvent(event.phase, "workflow_state",
                    review={"version": "investigation-state-v1", "state": state})
                if self.on_event is not None:
                    self.on_event(snapshot)
                self.events.append(snapshot)
        if self.on_event is not None:
            self.on_event(event)
        self.events.append(event)

    def _outcome(self, status: RunStatus, reason: str, report: FinalReport | None) -> InvestigationOutcome:
        return InvestigationOutcome(
            status, reason, self.candidates[-1] if self.candidates else None, report,
            tuple(self.events), self.model.attempts,
        )
