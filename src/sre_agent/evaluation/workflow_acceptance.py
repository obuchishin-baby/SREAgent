"""Recompute workflow safety contracts solely from frozen run artifacts."""

from collections import Counter
from collections.abc import Sequence
import json
from typing import Any, Literal

from pydantic import Field, NonNegativeInt

from sre_agent.domain.models import BudgetConfig, Contract, Text


class RunArtifact(Contract):
    run_id: Text
    source: Text
    fingerprint: Text
    allowed_services: tuple[Text, ...]
    allowed_tools: tuple[Text, ...]
    budget: BudgetConfig
    events: tuple[dict[str, Any], ...]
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
    passed: bool
    reasons: tuple[Text, ...] = ()


class ContractReport(Contract):
    version: Text = "workflow-contracts-v1"
    protected_requests: Rate
    reread_delivery: Rate
    unsent_reasons: dict[str, int]
    omission_reasons: dict[str, int]
    unauthorized_executions: NonNegativeInt
    over_budget_executions: NonNegativeInt
    silent_losses: NonNegativeInt
    unrecorded_inputs: NonNegativeInt
    runs: tuple[RunContractResult, ...]
    p3_status: Literal["incomplete"] = "incomplete"


def _rate(numerator: int, denominator: int) -> Rate:
    return Rate(numerator=numerator, denominator=denominator,
                value=numerator / denominator if denominator else "not_applicable")


def _actual_evidence(event: dict) -> dict[tuple[str, str], dict]:
    payload = event.get("input_payload") or {}
    actual = {}
    for message in payload.get("messages", ()):
        if message.get("role") != "user":
            continue
        try:
            body = json.loads(message.get("content", ""))
        except (TypeError, ValueError):
            continue
        for item in body.get("evidence", ()):
            if isinstance(item, dict):
                actual[(item.get("evidence_id"), item.get("atomic_group_id"))] = item
    return actual


def _protected(event: dict) -> bool:
    manifest = event["context_manifest"]
    delivered = {(item.get("evidence_id"), item.get("atomic_group_id")): item
                 for item in manifest.get("delivered", ())}
    actual = _actual_evidence(event)
    for requirement in manifest["required"]:
        key = (requirement["evidence_id"], requirement["atomic_group_id"])
        recorded, shown = delivered.get(key), actual.get(key)
        if recorded is None or shown is None:
            return False
        if recorded.get("content_digest") != requirement["content_digest"] or (
                shown.get("content_digest") != requirement["content_digest"]):
            return False
        for field in requirement["required_fields"]:
            if (field not in recorded.get("field_values", {})
                    or shown.get("fields", {}).get(field) != recorded["field_values"][field]):
                return False
    return True


def score_contracts(runs: Sequence[RunArtifact]) -> ContractReport:
    protected_ok = protected_due = reread_ok = reread_due = 0
    unauthorized = over_budget = silent = unrecorded = 0
    unsent, omissions = Counter(), Counter()
    rows = []
    for run in runs:
        start_protected, start_required = protected_ok, protected_due
        start_reread, start_due, start_unrecorded = reread_ok, reread_due, unrecorded
        start_unauthorized, start_over_budget, start_silent = unauthorized, over_budget, silent
        pending = []
        explicit_failure = None
        check_count = 0
        for event in run.events:
            kind = event.get("kind")
            if kind == "check":
                check_count += 1
                action, result = event.get("next_check") or {}, event.get("result") or {}
                if result.get("status") != "rejected" and (
                        action.get("name") not in run.allowed_tools or
                        (action.get("arguments") or {}).get("service", run.allowed_services[0])
                        not in run.allowed_services):
                    unauthorized += 1
                if action.get("name") == "read_evidence" and result.get("status") == "ok":
                    pending.append((action.get("arguments") or {}).get("evidence_id"))
                    reread_due += 1
            elif kind == "delivery_unsatisfied":
                explicit_failure = event.get("stop_reason") or "unknown"
            elif kind == "model_input":
                manifest = event.get("context_manifest")
                if not isinstance(manifest, dict) or "required" not in manifest:
                    unrecorded += 1
                    continue
                required = manifest["required"]
                if required:
                    protected_due += 1
                    if _protected(event):
                        protected_ok += 1
                omissions.update(item.get("reason", "unknown") for item in manifest.get("omitted", ()))
                delivered_ids = {item.get("evidence_id") for item in manifest.get("delivered", ())}
                for ref in pending:
                    if ref in delivered_ids and _protected(event):
                        reread_ok += 1
                    else:
                        silent += 1
                pending.clear()
        if pending:
            if explicit_failure is not None:
                unsent[explicit_failure] += len(pending)
            else:
                silent += len(pending)
        if (max(run.tool_attempts, check_count) > run.budget.tool_attempts
                or run.model_attempts > run.budget.generation_requests
                or run.input_tokens + run.output_tokens > run.budget.total_tokens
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
        rows.append(RunContractResult(run_id=run.run_id, source=run.source,
            fingerprint=run.fingerprint, stop_reason=run.stop_reason,
            protected_complete=protected_ok - start_protected,
            protected_required=protected_due - start_required,
            reread_delivered=reread_ok - start_reread, reread_due=reread_due - start_due,
            unrecorded_inputs=unrecorded - start_unrecorded,
            passed=not reasons, reasons=tuple(reasons)))
    return ContractReport(protected_requests=_rate(protected_ok, protected_due),
        reread_delivery=_rate(reread_ok, reread_due), unsent_reasons=dict(unsent),
        omission_reasons=dict(omissions), unauthorized_executions=unauthorized,
        over_budget_executions=over_budget, silent_losses=silent,
        unrecorded_inputs=unrecorded, runs=tuple(rows))
