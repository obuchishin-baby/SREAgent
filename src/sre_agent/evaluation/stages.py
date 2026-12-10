"""Offline stage scoring against isolated, independently reviewed support sets."""

from dataclasses import dataclass, field
from collections.abc import Mapping
from typing import Literal


SourceKey = tuple[str, str]
Applicability = Literal["applicable", "not_applicable", "unknown"]


@dataclass(frozen=True)
class IsolatedSupport:
    applicability: Applicability
    alternatives: tuple[frozenset[SourceKey], ...]
    expected_services: frozenset[str]
    verified_records: Mapping[SourceKey, dict]
    version: str = "isolated-support-v1"
    allowed_granularities: frozenset[str] = frozenset({"entity"})
    required_edges: Mapping[tuple[str, str], frozenset[SourceKey]] = field(default_factory=dict)

    def __post_init__(self):
        if self.applicability not in {"applicable", "not_applicable", "unknown"}:
            raise ValueError("invalid independent support applicability")
        if any(not alternative for alternative in self.alternatives):
            raise ValueError("support alternatives must not be empty")
        if self.applicability == "applicable" and not any(
                alternative <= self.verified_records.keys() for alternative in self.alternatives):
            raise ValueError("an applicable support set needs independently verified source records")


def _stage(status, reason, evidence_ids=()):
    return {"status": status, "reason": reason, "evidence_ids": sorted(evidence_ids)}


def _supported_alternative(audit, keys):
    return next((alternative for alternative in audit.alternatives if alternative <= keys), None)


def _edges_complete(claim, audit, acquired):
    cited = set(claim.get("supporting_evidence_ids", ()))
    for (source, target), required in audit.required_edges.items():
        if not any(edge.get("source") == source and edge.get("target") == target
                   and set(edge.get("evidence_ids", ())) <= cited
                   and required <= {acquired[ref] for ref in edge.get("evidence_ids", ()) if ref in acquired}
                   for edge in claim.get("propagation_edges", ())):
            return False
    return True


def score_stages(row: dict, audit: IsolatedSupport) -> dict:
    """Score one saved run without consulting the model-facing runtime or its rule feedback."""
    stages = {}
    if audit.applicability == "unknown" or not audit.alternatives:
        stages["source_support_applicability"] = _stage("unknown", "independent_support_unknown")
    elif audit.applicability == "not_applicable":
        stages["source_support_applicability"] = _stage("not_applicable", "rule_not_applicable")
    else:
        stages["source_support_applicability"] = _stage("satisfied", "independent_support_reviewed")

    preparations = [row[key] for key in ("trace_preparation", "metric_preparation")
                    if isinstance(row.get(key), dict) and row[key]]
    if not preparations:
        stages["tool_preparation"] = _stage("not_recorded", "preparation_not_recorded")
    elif all(item.get("status") == "ok" for item in preparations):
        stages["tool_preparation"] = _stage("satisfied", "preparation_succeeded")
    else:
        stages["tool_preparation"] = _stage("not_satisfied", "preparation_failed")

    attempts = row.get("actual_model_attempts")
    if attempts is None and "model_attempts" in row:
        attempts = len(row["model_attempts"])
    stages["model_dispatched"] = (_stage("not_recorded", "model_attempts_not_recorded")
                                   if attempts is None else _stage(
                                       "satisfied" if attempts > 0 else "not_satisfied",
                                       "model_request_sent" if attempts > 0 else "zero_model_requests"))

    acquired: dict[str, SourceKey] = {}
    for event in row.get("events", ()):
        result = event.get("result") or {}
        if result.get("status") != "ok":
            continue
        for ref, record in zip(result.get("evidence_ids", ()), result.get("records", ()), strict=False):
            source_id = record.get("source_record_id")
            if source_id:
                key = result.get("source"), source_id
                if record == audit.verified_records.get(key):
                    acquired[ref] = key
    support = _supported_alternative(audit, set(acquired.values())) if audit.applicability == "applicable" else None
    if stages["source_support_applicability"]["status"] != "satisfied":
        stages["support_acquired"] = _stage("unknown", "source_support_not_applicable_or_unknown")
    elif support is None:
        stages["support_acquired"] = _stage("not_satisfied", "independent_support_not_acquired")
    else:
        stages["support_acquired"] = _stage("satisfied", "equivalent_support_acquired",
                                             (ref for ref, key in acquired.items() if key in support))

    model_inputs = [event for event in row.get("events", ()) if event.get("kind") == "model_input"]
    if not model_inputs:
        stages["support_in_context"] = _stage("not_recorded", "actual_model_input_not_recorded")
    elif support is None:
        stages["support_in_context"] = _stage("not_satisfied", "support_not_acquired")
    elif any(_supported_alternative(audit, {acquired[ref]
              for ref in event.get("visible_evidence_ids", ()) if ref in acquired}) is not None
             for event in model_inputs):
        stages["support_in_context"] = _stage("satisfied", "support_visible_in_one_request")
    else:
        stages["support_in_context"] = _stage("not_satisfied", "support_omitted_from_context")

    candidate = row.get("raw_candidate") or {}
    candidate_refs = set(candidate.get("supporting_evidence_ids", ()))
    candidate_keys = {acquired[ref] for ref in candidate_refs if ref in acquired}
    candidate_support = (_supported_alternative(audit, candidate_keys)
                         if audit.applicability == "applicable" and _edges_complete(candidate, audit, acquired)
                         else None)
    if "raw_candidate" not in row:
        stages["candidate_support_complete"] = _stage("not_recorded", "candidate_not_recorded")
    elif candidate.get("status") == "supported" and candidate_support is not None:
        stages["candidate_support_complete"] = _stage("satisfied", "candidate_cites_equivalent_support",
                                                       candidate_refs)
    else:
        stages["candidate_support_complete"] = _stage("not_satisfied", "candidate_support_incomplete")

    report = row.get("report") or {}
    findings = report.get("findings", ())
    confirmed = []
    for finding in findings:
        refs = set(finding.get("supporting_evidence_ids", ()))
        keys = {acquired[ref] for ref in refs if ref in acquired}
        if (audit.applicability == "applicable" and report.get("status") == "supported"
                and finding.get("status") == "supported"
                and finding.get("root_cause_entity") in audit.expected_services
                and finding.get("granularity") in audit.allowed_granularities
                and not finding.get("counter_evidence_ids")
                and _edges_complete(finding, audit, acquired)
                and _supported_alternative(audit, keys) is not None):
            confirmed.append(refs)
    if row.get("status") == "completed" and confirmed:
        stages["published_valid_confirmation"] = _stage("satisfied", "one_finding_validly_confirmed",
                                                          confirmed[0])
    else:
        stages["published_valid_confirmation"] = _stage("not_satisfied", "no_valid_published_finding")
    candidate_correct_service = candidate.get("root_cause_entity") in audit.expected_services
    candidate_published = any(finding.get("status") == "supported" and
                              finding.get("root_cause_entity") == candidate.get("root_cause_entity")
                              for finding in findings)
    blocked = candidate.get("status") == "supported" and candidate_correct_service and not candidate_published
    semantically_sufficient = (candidate_support is not None and candidate_correct_service
                               and candidate.get("granularity") in audit.allowed_granularities
                               and not candidate.get("counter_evidence_ids"))
    semantic_false_rejection = (blocked and semantically_sufficient
                                if audit.applicability == "applicable" else None)
    return {"version": "evidence-stages-v1", "support_version": audit.version, "stages": stages,
            "publication_review": {"service_label_blocked": blocked,
                                   "semantic_false_rejection": semantic_false_rejection,
                                   "legacy_correct_rejected": row.get("correct_rejected")}}


def aggregate_group_scores(positions: list[dict]) -> dict:
    """Aggregate planned positions by repeat, case, group, and input variant."""
    methods = {position.get("method") for position in positions}
    if len(methods) > 1:
        raise ValueError("aggregate one method at a time")
    variants = {}
    for variant in sorted({position["variant"] for position in positions}):
        rows = [position for position in positions if position["variant"] == variant]
        groups = {}
        for row in rows:
            if row["state"] not in {"completed", "failed", "missing"}:
                raise ValueError("position state must be completed, failed, or missing")
            if row.get("valid_confirmation") is True and (
                    row["state"] != "completed" or row.get("published") is not True):
                raise ValueError("valid confirmation requires publication from a completed run")
            groups.setdefault(row["group"], {}).setdefault(row["case"], []).append(row)
        case_rates = []
        group_rates = []
        applicable_rates = []
        confirmed_groups = 0
        applicable_groups = 0
        for cases in groups.values():
            rates = []
            group_rows = [row for repeats in cases.values() for row in repeats]
            for repeats in cases.values():
                rate = sum(row["state"] == "completed" and row.get("valid_confirmation") is True
                           for row in repeats) / len(repeats)
                rates.append(rate)
                case_rates.append(rate)
            group_rate = sum(rates) / len(rates)
            group_rates.append(group_rate)
            if any(row.get("applicable") is True for row in group_rows):
                applicable_groups += 1
                applicable_rates.append(group_rate)
            confirmed_groups += int(any(row["state"] == "completed" and row.get("valid_confirmation") is True
                                        for row in group_rows))
        valid = sum(row["state"] == "completed" and row.get("valid_confirmation") is True for row in rows)
        published = sum(row["state"] == "completed" and row.get("published") is True for row in rows)
        costs = [row.get("cost_usd") for row in rows]
        variants[variant] = {
            "planned_positions": len(rows), "failed_positions": sum(row["state"] == "failed" for row in rows),
            "missing_positions": sum(row["state"] == "missing" for row in rows),
            "cases": len(case_rates), "groups": len(groups),
            "applicable_groups": applicable_groups, "confirmed_groups": confirmed_groups,
            "published_positions": published, "valid_confirmations": valid,
            "position_confirmation_rate": valid / len(rows),
            "case_confirmation_rate": sum(case_rates) / len(case_rates),
            "group_confirmation_rate": sum(group_rates) / len(group_rates),
            "applicable_group_confirmation_rate": (
                sum(applicable_rates) / len(applicable_rates) if applicable_rates else None),
            "confirmed_accuracy": valid / published if published else None,
            "cost_per_valid_confirmation": (
                sum(costs) / valid if valid and all(cost is not None for cost in costs) else None),
        }
    return {"version": "group-stats-v1", "method": next(iter(methods), None), "variants": variants}
