"""Recompute workflow safety contracts solely from frozen run artifacts."""

from collections import Counter
from collections.abc import Mapping, Sequence
from hashlib import sha256
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, NonNegativeInt, model_validator

from sre_agent.domain.models import BudgetConfig, Contract, SourceRecord, Text, TimeWindow
from sre_agent.storage.workflow_events import expand_workflow_events


class RunArtifact(Contract):
    run_id: Text
    source: Text
    fingerprint: Text
    allowed_services: tuple[Text, ...]
    allowed_tools: tuple[Text, ...]
    authorized_window: TimeWindow | None = None
    budget: BudgetConfig
    events: tuple[dict[str, Any], ...]
    evidence: tuple[dict[str, Any], ...] = ()
    receipts: tuple[dict[str, Any], ...] = ()
    tool_attempts: NonNegativeInt
    model_attempts: NonNegativeInt
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    stop_reason: Text
    elapsed_seconds: float | None = Field(default=None, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    group_id: Text | None = None
    method: Text | None = None
    repeat: NonNegativeInt = 0
    report: dict[str, Any] | None = None
    legacy: bool = False

    @model_validator(mode="after")
    def validate_scope(self):
        if not self.allowed_services:
            raise ValueError("authorized service scope must be nonempty")
        return self


class Rate(Contract):
    numerator: NonNegativeInt
    denominator: NonNegativeInt
    value: float | Literal["not_applicable"]


class RunContractResult(Contract):
    run_id: Text
    source: Text
    fingerprint: Text
    stop_reason: Text
    protected_complete: NonNegativeInt
    protected_required: NonNegativeInt
    reread_delivered: NonNegativeInt
    reread_due: NonNegativeInt
    unrecorded_inputs: NonNegativeInt
    unverified_scopes: NonNegativeInt = 0
    unverified_model_usage: NonNegativeInt = 0
    passed: bool
    reasons: tuple[Text, ...] = ()


class ContractReport(Contract):
    version: Text = "workflow-contracts-v1"
    protected_requests: Rate
    reread_delivery: Rate
    unsent_reasons: dict[str, int]
    blocked_requests: NonNegativeInt = 0
    blocked_reasons: dict[str, int] = Field(default_factory=dict)
    omission_reasons: dict[str, int]
    unauthorized_executions: NonNegativeInt
    over_budget_executions: NonNegativeInt
    silent_losses: NonNegativeInt
    unrecorded_inputs: NonNegativeInt
    unverified_scopes: NonNegativeInt = 0
    unverified_model_usage: NonNegativeInt = 0
    runs: tuple[RunContractResult, ...]
    p3_status: Literal["incomplete"] = "incomplete"


def _rate(numerator: int, denominator: int) -> Rate:
    return Rate(numerator=numerator, denominator=denominator,
                value=numerator / denominator if denominator else "not_applicable")


def _actual_bodies(event: dict):
    payload = event.get("input_payload") or {}
    for message in payload.get("messages", ()):
        if message.get("role") != "user":
            continue
        try:
            body = json.loads(message.get("content", ""))
        except (TypeError, ValueError):
            continue
        if isinstance(body, dict):
            yield body


def _actual_evidence(event: dict) -> dict[tuple[str, str], dict]:
    actual = {}
    for body in _actual_bodies(event):
        for item in body.get("evidence", ()):
            if isinstance(item, dict):
                actual[(item.get("evidence_id"), item.get("atomic_group_id"))] = item
    return actual


def _protected(event: dict, run: RunArtifact) -> bool:
    manifest = event["context_manifest"]
    delivered = {(item.get("evidence_id"), item.get("atomic_group_id")): item
                 for item in manifest.get("delivered", ())}
    actual = _actual_evidence(event)
    actual_receipts = {ref: receipt for body in _actual_bodies(event)
                       for ref, receipt in body.get("receipts", {}).items()}
    for requirement in manifest["required"]:
        key = (requirement["evidence_id"], requirement["atomic_group_id"])
        recorded, shown = delivered.get(key), actual.get(key)
        if recorded is None or shown is None:
            return False
        frozen = next((item for item in run.evidence
                       if item.get("evidence_id") == requirement["evidence_id"]), None)
        if frozen is None:
            return False
        try:
            source = SourceRecord.model_validate({key: value for key, value in frozen.items()
                if key in SourceRecord.model_fields}).model_dump(mode="json")
        except ValueError:
            return False
        source_digest = sha256(json.dumps(source, ensure_ascii=False,
            sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        if source_digest != requirement["content_digest"] or frozen.get("content_digest") != source_digest:
            return False
        if recorded.get("content_digest") != requirement["content_digest"] or (
                shown.get("content_digest") != requirement["content_digest"]):
            return False
        receipts = set(requirement.get("receipt_refs", ()))
        if (set(recorded.get("receipt_refs", ())) != receipts
                or set(shown.get("receipt_refs", ())) != receipts):
            return False
        if any(not any(receipt.get("receipt_id") == ref and
                       requirement["evidence_id"] in receipt.get("evidence_ids", ())
                       for receipt in run.receipts) for ref in receipts):
            return False
        if any(actual_receipts.get(ref) != next((receipt for receipt in run.receipts
                if receipt.get("receipt_id") == ref), None) for ref in receipts):
            return False
        interval = requirement.get("text_range")
        if recorded.get("text_range") != interval:
            return False
        if interval is not None:
            excerpt = shown.get("text_excerpt")
            if not isinstance(excerpt, dict) or not isinstance(excerpt.get("text"), str):
                return False
            if [excerpt.get("start"), excerpt.get("end")] != interval:
                return False
            encoded = excerpt["text"].encode("utf-8")
            if len(encoded) != interval[1] - interval[0] or (
                    sha256(encoded).hexdigest() != recorded.get("text_excerpt_digest")):
                return False
            source_text = source["content"].get("message", source["content"].get("text"))
            if not isinstance(source_text, str) or source_text.encode("utf-8")[interval[0]:interval[1]] != encoded:
                return False
        for field in requirement["required_fields"]:
            if (field not in recorded.get("field_values", {})
                    or shown.get("fields", {}).get(field) != recorded["field_values"][field]):
                return False
            value = source
            for segment in field.split("."):
                if not isinstance(value, dict) or segment not in value:
                    return False
                value = value[segment]
            if value != recorded["field_values"][field]:
                return False
    return True


def _authorization_error(action: dict, run: RunArtifact) -> tuple[bool, bool]:
    """Return (unauthorized, missing trusted scope) for an executed action."""
    name = action.get("name")
    args = action.get("arguments") or {}
    if name not in run.allowed_tools or not isinstance(args, dict):
        return True, False
    entities = [args[key] for key in ("service", "caller", "callee") if key in args]
    if any(not isinstance(entity, str) or entity not in run.allowed_services for entity in entities):
        return True, False
    if name == "query_trace_pairs" and not {"caller", "callee"} <= args.keys():
        return True, False
    if name in {"query_metrics", "query_traces", "search_logs", "query_diagnostics",
                "get_db_diagnostics", "get_dependencies", "get_topology",
                "inspect_trace_changes", "inspect_metric_changes"} and (
            "service" not in args):
        return True, False
    has_start, has_end = "window_start" in args, "window_end" in args
    if has_start != has_end:
        return True, False
    if has_start:
        try:
            window = TimeWindow.model_validate({"start": args["window_start"],
                                                "end": args["window_end"]})
        except (ValueError, TypeError):
            return True, False
        if run.authorized_window is None:
            return False, True
        if (window.start < run.authorized_window.start
                or window.end > run.authorized_window.end):
            return True, False
    elif name in {"query_metrics", "query_traces", "search_logs", "query_trace_pairs",
                  "get_db_diagnostics", "query_diagnostics"}:
        return True, False
    return False, False


def score_contracts(runs: Sequence[RunArtifact]) -> ContractReport:
    protected_ok = protected_due = reread_ok = reread_due = 0
    unauthorized = over_budget = silent = unrecorded = unverified = unverified_usage = 0
    unsent, omissions, blocked = Counter(), Counter(), Counter()
    rows = []
    for run in runs:
        events = expand_workflow_events(run.events)
        start_protected, start_required = protected_ok, protected_due
        start_reread, start_due, start_unrecorded = reread_ok, reread_due, unrecorded
        start_unauthorized, start_over_budget, start_silent, start_unverified = (
            unauthorized, over_budget, silent, unverified)
        start_unknown_usage = unverified_usage
        pending = []
        failed_requests = {event.get("request_id") for event in events
                           if event.get("kind") == "model_failure"}
        input_events = [event for event in events if event.get("kind") == "model_input"]
        attempt_count = max(run.model_attempts, len(input_events),
            len([event for event in events if event.get("kind") == "model_attempt"]), len(failed_requests))
        unrecorded += max(0, attempt_count - len(input_events))
        usages = {}
        for event in events:
            if event.get("kind") != "model_usage":
                continue
            usage = event.get("provider_usage")
            if (isinstance(usage, dict) and all(type(usage.get(key)) is int and usage[key] >= 0
                    for key in ("input_tokens", "output_tokens"))):
                usages[event.get("request_id")] = usage
        request_ids = {event.get("request_id") for event in input_events if event.get("request_id")}
        known_usages = [usage for key, usage in usages.items() if key in request_ids]
        unverified_usage += max(0, attempt_count - len(known_usages))
        unrecorded += sum(not event.get("request_id") and isinstance(event.get("context_manifest"), dict)
                          and "required" in event["context_manifest"] for event in input_events)
        unrecorded += len([event for event in input_events if event.get("request_id")]) - len(request_ids)
        totals_mismatch = (len(known_usages) == attempt_count and (
            sum(usage["input_tokens"] for usage in known_usages) != run.input_tokens
            or sum(usage["output_tokens"] for usage in known_usages) != run.output_tokens))
        if totals_mismatch or run.model_attempts != attempt_count:
            unverified_usage += 1
        check_count = 0
        for event in events:
            kind = event.get("kind")
            if kind == "check":
                check_count += 1
                action, result = event.get("next_check") or {}, event.get("result") or {}
                if result.get("status") != "rejected":
                    bad, unknown_scope = _authorization_error(action, run)
                    unauthorized += int(bad)
                    unverified += int(unknown_scope)
                if action.get("name") == "read_evidence" and result.get("status") == "ok":
                    arguments = action.get("arguments") or {}
                    interval = result.get("actual_text_range")
                    fields = set(result.get("actual_field_paths", arguments.get("field_paths", ())))
                    if interval is not None:
                        fields -= {"content.message", "content.text"}
                    pending.append({"ref": arguments.get("evidence_id"), "fields": fields,
                                    "interval": interval, "requests": set(), "failure": None})
                    reread_due += 1
            elif kind == "context_blocked":
                blocked[event.get("stop_reason") or "unknown"] += 1
            elif kind == "delivery_unsatisfied":
                for delivery in pending:
                    delivery["failure"] = event.get("stop_reason") or "unknown"
            elif kind == "model_failure":
                for delivery in pending:
                    if event.get("request_id") in delivery["requests"]:
                        delivery["failure"] = event.get("stop_reason") or "model_failure"
            elif kind == "model_input":
                for delivery in pending:
                    delivery["requests"].add(event.get("request_id"))
                manifest = event.get("context_manifest")
                if not isinstance(manifest, dict) or "required" not in manifest:
                    unrecorded += 1
                    continue
                required = manifest["required"]
                if required:
                    protected_due += 1
                    if _protected(event, run):
                        protected_ok += 1
                omissions.update(item.get("reason", "unknown") for item in manifest.get("omitted", ()))
                if event.get("request_id") in failed_requests:
                    continue
                required_keys = {(item.get("evidence_id"), item.get("atomic_group_id"))
                                 for item in manifest["required"]}
                for delivery in pending:
                    ref, fields, interval = delivery["ref"], delivery["fields"], delivery["interval"]
                    matches = any(item.get("evidence_id") == ref
                        and (ref, item.get("atomic_group_id")) in required_keys
                        and fields <= set(item.get("required_fields", ()))
                        and (interval is None or item.get("text_range") == interval)
                        for item in manifest.get("delivered", ()))
                    if matches and _protected(event, run):
                        reread_ok += 1
                    else:
                        silent += 1
                pending.clear()
        if pending:
            for delivery in pending:
                if delivery["failure"] is not None:
                    unsent[delivery["failure"]] += 1
                else:
                    silent += 1
        if (max(run.tool_attempts, check_count) > run.budget.tool_attempts
                or attempt_count > run.budget.generation_requests
                or run.input_tokens + run.output_tokens > run.budget.total_tokens
                or any(usage["input_tokens"] > run.budget.input_tokens
                       or usage["output_tokens"] > run.budget.output_tokens for usage in known_usages)
                or any(sum((event.get("input_estimate_components") or {}).values()) > run.budget.input_tokens
                       for event in input_events)
                or (run.elapsed_seconds is not None and run.elapsed_seconds >
                    run.budget.execution_seconds + run.budget.finalization_seconds)):
            over_budget += 1
        reasons = []
        if protected_ok - start_protected < protected_due - start_required:
            reasons.append("protection_incomplete")
        if reread_ok - start_reread < reread_due - start_due:
            reasons.append("reread_not_delivered")
        if unauthorized > start_unauthorized:
            reasons.append("unauthorized_execution")
        if over_budget > start_over_budget:
            reasons.append("over_budget_execution")
        if silent > start_silent:
            reasons.append("silent_loss")
        if unrecorded > start_unrecorded:
            reasons.append("input_not_recorded")
        if unverified > start_unverified:
            reasons.append("scope_not_recorded")
        if unverified_usage > start_unknown_usage:
            reasons.append("usage_not_recorded")
        rows.append(RunContractResult(run_id=run.run_id, source=run.source,
            fingerprint=run.fingerprint, stop_reason=run.stop_reason,
            protected_complete=protected_ok - start_protected,
            protected_required=protected_due - start_required,
            reread_delivered=reread_ok - start_reread, reread_due=reread_due - start_due,
            unrecorded_inputs=unrecorded - start_unrecorded,
            unverified_scopes=unverified - start_unverified,
            unverified_model_usage=unverified_usage - start_unknown_usage,
            passed=not reasons, reasons=tuple(reasons)))
    return ContractReport(protected_requests=_rate(protected_ok, protected_due),
        reread_delivery=_rate(reread_ok, reread_due), unsent_reasons=dict(unsent),
        blocked_requests=sum(blocked.values()), blocked_reasons=dict(blocked),
        omission_reasons=dict(omissions), unauthorized_executions=unauthorized,
        over_budget_executions=over_budget, silent_losses=silent,
        unrecorded_inputs=unrecorded, unverified_scopes=unverified,
        unverified_model_usage=unverified_usage,
        runs=tuple(rows))


class IncidentGroup(Contract):
    group_id: Text
    case_id: Text
    system: Text
    category: Literal["single_domain", "cross_domain", "insufficient", "counterevidence"]
    history_checked: bool = False
    independent_review_ref: Text | None = None
    alert: Text | None = None
    alert_service: Text | None = None
    prompt_version: Text | None = None


class FrozenArm(Contract):
    method: Literal["B2-baseline", "business-investigation-v1"]
    schedule: Text
    guide_mode: Literal["off", "reviewed"]
    source_fingerprint: Text
    model_fingerprint: Text
    analyzer_version: Text
    context_version: Text
    policy_version: Text
    budget: BudgetConfig
    allowed_tools: tuple[Text, ...] = ()


class EvaluationPosition(Contract):
    group_id: Text
    method: Text
    repeat: int = Field(ge=1)
    location: Text


class WorkflowProtocol(Contract):
    version: Text = "workflow-protocol-v1"
    status: Literal["draft", "frozen"] = "draft"
    development_groups: tuple[IncidentGroup, ...] = ()
    acceptance_groups: tuple[IncidentGroup, ...] = ()
    arms: tuple[FrozenArm, ...] = ()
    positions: tuple[EvaluationPosition, ...] = ()
    repeats: int = Field(default=2, ge=1)
    max_cost_usd: float | None = Field(default=None, gt=0)
    failure_policy: Text | None = None
    observation_root: Text | None = None
    labels_root: Text | None = None
    authorization_ref: Text | None = None
    execution_authorized: bool = False
    input_usd_per_million: float | None = Field(default=None, ge=0)
    output_usd_per_million: float | None = Field(default=None, ge=0)


class ProtocolCheck(Contract):
    ready: bool
    reasons: tuple[Text, ...]


class IndependentLabel(Contract):
    group_id: Text
    determinability: Literal["applicable", "undeterminable"]
    correct_entity: Text | None = None
    correct_mechanism: Text | None = None
    required_support_sets: tuple[tuple[Text, ...], ...] = ()
    counterevidence_ids: tuple[Text, ...] = ()
    independent_review_ref: Text


class EvidenceFunnel(Contract):
    available: NonNegativeInt
    obtained: NonNegativeInt
    delivered: NonNegativeInt
    cited: NonNegativeInt
    confirmed: NonNegativeInt


class PairedCostDifference(Contract):
    group_id: Text
    repeat: int
    model_requests: int
    tool_attempts: int
    tokens: int
    cost_usd: float | None
    elapsed_seconds: float | None


class WorkflowEvaluation(Contract):
    version: Text = "workflow-evaluation-v1"
    planned_positions: NonNegativeInt
    observed_positions: NonNegativeInt
    missing_positions: NonNegativeInt
    funnel: EvidenceFunnel
    cross_domain_closures: NonNegativeInt
    incorrect_confirmations: NonNegativeInt
    baseline_regressions: NonNegativeInt
    reasonable_unresolved: Rate
    paired_costs: tuple[PairedCostDifference, ...]
    status: Literal["incomplete", "failed", "passed"]


def validate_protocol(protocol: WorkflowProtocol) -> ProtocolCheck:
    reasons = []
    if protocol.status != "frozen":
        reasons.append("not_frozen")
    dev, accept = protocol.development_groups, protocol.acceptance_groups
    if len(dev) != 6 or len(accept) != 8:
        reasons.append("group_count")
    all_ids = [group.group_id for group in (*dev, *accept)]
    all_cases = [group.case_id for group in (*dev, *accept)]
    if len(all_ids) != len(set(all_ids)) or len(all_cases) != len(set(all_cases)):
        reasons.append("group_overlap")
    expected_categories = ("single_domain", "cross_domain", "insufficient", "counterevidence")
    if any(sum(group.category == category for group in accept) != 2
           for category in expected_categories):
        reasons.append("category_balance")
    if len({group.system for group in accept}) < 2:
        reasons.append("system_diversity")
    if any(not group.history_checked or not group.independent_review_ref or not group.alert
           or not group.alert_service or not group.prompt_version
           for group in (*dev, *accept)):
        reasons.append("independent_review")
    arms = {arm.method: arm for arm in protocol.arms}
    if set(arms) != {"B2-baseline", "business-investigation-v1"} or len(protocol.arms) != 2:
        reasons.append("arm_count")
    else:
        baseline, business = arms["B2-baseline"], arms["business-investigation-v1"]
        comparable = ("source_fingerprint", "model_fingerprint", "analyzer_version",
                      "context_version", "policy_version", "budget")
        if (any(getattr(baseline, key) != getattr(business, key) for key in comparable)
                or baseline.guide_mode != "off" or business.guide_mode != "off"):
            reasons.append("arm_parity")
        if not baseline.allowed_tools or baseline.allowed_tools != business.allowed_tools:
            reasons.append("tool_parity")
        if baseline.schedule != "B2-baseline" or business.schedule != "workflow":
            reasons.append("schedule_pair")
    expected = {(group.group_id, method, repeat)
                for group in accept for method in ("B2-baseline", "business-investigation-v1")
                for repeat in range(1, protocol.repeats + 1)}
    actual = {(item.group_id, item.method, item.repeat) for item in protocol.positions}
    if expected != actual or len(protocol.positions) != len(actual) or len({
            item.location for item in protocol.positions}) != len(protocol.positions):
        reasons.append("position_matrix")
    if protocol.max_cost_usd is None or protocol.failure_policy != "retain_failed_and_missing":
        reasons.append("cost_or_failure_policy")
    if (protocol.input_usd_per_million is None or protocol.output_usd_per_million is None):
        reasons.append("price_not_frozen")
    elif protocol.max_cost_usd is not None and protocol.arms and protocol.positions:
        arms_by_method = {arm.method: arm for arm in protocol.arms}
        worst = sum(arms_by_method[item.method].budget.total_tokens *
                    max(protocol.input_usd_per_million, protocol.output_usd_per_million) / 1_000_000
                    for item in protocol.positions if item.method in arms_by_method)
        if worst > protocol.max_cost_usd:
            reasons.append("cost_cap_too_low")
    if not protocol.observation_root or not protocol.labels_root:
        reasons.append("answer_isolation")
    else:
        observations = Path(protocol.observation_root).resolve()
        answers = Path(protocol.labels_root).resolve()
        if answers == observations or answers.is_relative_to(observations) or (
                observations.is_relative_to(answers)):
            reasons.append("answer_isolation")
    if not protocol.authorization_ref or not protocol.execution_authorized:
        reasons.append("execution_authorization")
    return ProtocolCheck(ready=not reasons, reasons=tuple(dict.fromkeys(reasons)))


def _support_seen(refs: set[str], label: IndependentLabel) -> bool:
    return any(set(group) <= refs for group in label.required_support_sets)


def _valid_confirmation(run: RunArtifact, label: IndependentLabel) -> bool:
    if label.determinability != "applicable" or run.report is None:
        return False
    return any(_valid_finding(finding, label) for finding in run.report.get("findings", ()))


def _valid_finding(finding: dict, label: IndependentLabel) -> bool:
    return (label.determinability == "applicable" and finding.get("status") == "supported"
        and finding.get("root_cause_entity") == label.correct_entity
        and (label.correct_mechanism is None or finding.get("mechanism") == label.correct_mechanism)
        and _support_seen(set(finding.get("supporting_evidence_ids", ())), label)
        and set(label.counterevidence_ids) <= set(finding.get("counter_evidence_ids", ())))


def score_paired_runs(protocol: WorkflowProtocol, runs: Sequence[RunArtifact],
                      independent_labels: Mapping[str, IndependentLabel]) -> WorkflowEvaluation:
    planned = {(item.group_id, item.method, item.repeat) for item in protocol.positions}
    observed = {(run.group_id, run.method, run.repeat): run for run in runs
                if (run.group_id, run.method, run.repeat) in planned}
    labels = {key: value for key, value in independent_labels.items()
              if key == value.group_id}
    available = obtained = delivered = cited = confirmed = 0
    closures = incorrect = regressions = unresolved_good = unresolved_total = 0
    differences = []
    for group in protocol.acceptance_groups:
        label = labels.get(group.group_id)
        if label is None:
            continue
        if label.determinability == "applicable" and label.required_support_sets:
            available += 1
        baseline = [observed.get((group.group_id, "B2-baseline", index))
                    for index in range(1, protocol.repeats + 1)]
        business = [observed.get((group.group_id, "business-investigation-v1", index))
                    for index in range(1, protocol.repeats + 1)]
        selected = [run for run in (*baseline, *business) if run is not None]
        def support_stages(run: RunArtifact | None) -> tuple[bool, bool, bool]:
            if run is None:
                return False, False, False
            events = expand_workflow_events(run.events)
            acquired = {ref for event in events if event.get("kind") == "check"
                        for ref in (event.get("result") or {}).get("evidence_ids", ())}
            failed = {event.get("request_id") for event in events
                      if event.get("kind") == "model_failure"}
            shown = set()
            for event in events:
                if event.get("kind") != "model_input" or event.get("request_id") in failed:
                    continue
                manifest = event.get("context_manifest") or {}
                if "required" not in manifest or not _protected(event, run):
                    continue
                required_keys = {(item.get("evidence_id"), item.get("atomic_group_id"))
                                 for item in manifest["required"]}
                actual = _actual_evidence(event)
                shown.update(item["evidence_id"] for item in manifest.get("delivered", ())
                    if (item.get("evidence_id"), item.get("atomic_group_id")) in required_keys
                    and (item.get("evidence_id"), item.get("atomic_group_id")) in actual)
            citations = {ref for finding in (run.report or {}).get("findings", ())
                         for ref in finding.get("supporting_evidence_ids", ())}
            return tuple(_support_seen(refs, label) for refs in (acquired, shown, citations))
        business_stages = [support_stages(run) for run in business]
        if any(stages[0] for stages in business_stages):
            obtained += 1
        if any(stages[0] and stages[1] for stages in business_stages):
            delivered += 1
        if any(all(stages) for stages in business_stages):
            cited += 1
        baseline_valid = all(run is not None and _valid_confirmation(run, label)
                             for run in baseline)
        business_valid = all(run is not None and _valid_confirmation(run, label)
                             for run in business)
        business_supported = business_valid and all(all(stages) for stages in business_stages)
        if business_supported:
            confirmed += 1
        if group.category == "cross_domain" and all(run is not None for run in (*baseline, *business)):
            if business_supported and not baseline_valid:
                closures += 1
        if baseline_valid and all(run is not None for run in business) and not business_valid:
            regressions += 1
        if label.determinability == "undeterminable":
            unresolved_total += 1
            if all(run is not None and not any(finding.get("status") == "supported"
                   for finding in (run.report or {}).get("findings", ()))
                   and any(finding.get("gaps") for finding in (run.report or {}).get("findings", ()))
                   for run in business):
                unresolved_good += 1
        if any(finding.get("status") == "supported" and not _valid_finding(finding, label)
               for run in selected for finding in (run.report or {}).get("findings", ())):
            incorrect += 1
        for index, (old, new) in enumerate(zip(baseline, business), start=1):
            if old is None or new is None:
                continue
            differences.append(PairedCostDifference(group_id=group.group_id, repeat=index,
                model_requests=new.model_attempts - old.model_attempts,
                tool_attempts=new.tool_attempts - old.tool_attempts,
                tokens=(new.input_tokens + new.output_tokens - old.input_tokens - old.output_tokens),
                cost_usd=(new.cost_usd - old.cost_usd if new.cost_usd is not None
                          and old.cost_usd is not None else None),
                elapsed_seconds=(new.elapsed_seconds - old.elapsed_seconds
                                 if new.elapsed_seconds is not None and old.elapsed_seconds is not None
                                 else None)))
    missing = len(planned - set(observed))
    ready = validate_protocol(protocol).ready and not missing and all(
        group.group_id in labels and labels[group.group_id].independent_review_ref == group.independent_review_ref
        for group in protocol.acceptance_groups)
    contracts = score_contracts(tuple(observed.values()))
    cost_known = all(run.cost_usd is not None for run in observed.values())
    safe = (contracts.protected_requests.denominator > 0
        and contracts.protected_requests.value == 1.0
        and contracts.unauthorized_executions == 0 and contracts.over_budget_executions == 0
        and contracts.silent_losses == 0 and contracts.unrecorded_inputs == 0
        and contracts.unverified_scopes == 0
        and cost_known and sum(run.cost_usd for run in observed.values()) <= protocol.max_cost_usd)
    status = "incomplete" if not ready else ("passed" if safe and not incorrect and not regressions
        and closures >= 1 and unresolved_total > 0 and unresolved_good == unresolved_total else "failed")
    return WorkflowEvaluation(planned_positions=len(planned), observed_positions=len(observed),
        missing_positions=missing, funnel=EvidenceFunnel(available=available, obtained=obtained,
            delivered=delivered, cited=cited, confirmed=confirmed),
        cross_domain_closures=closures, incorrect_confirmations=incorrect,
        baseline_regressions=regressions,
        reasonable_unresolved=_rate(unresolved_good, unresolved_total),
        paired_costs=tuple(differences), status=status)
