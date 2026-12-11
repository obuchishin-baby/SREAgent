"""Compare frozen publication rules on one saved candidate without changing it."""

from sre_agent.agent.public_validation import (
    validate_external_candidate, validate_external_candidate_v2, validate_external_candidate_v3,
)
from sre_agent.agent.validation import observed_evidence


EXTERNAL_RULES = {
    "v1": validate_external_candidate,
    "v2": validate_external_candidate_v2,
    "v3": validate_external_candidate_v3,
}


def compare_external_rule_versions(context, candidate, ledger, results):
    if not context.software_version.startswith("ops-lite-"):
        return {version: {"status": "not_applicable", "reasons": [],
                          "supported_granularity": None} for version in EXTERNAL_RULES}
    observed = observed_evidence(ledger, context, results)
    comparison = {}
    for version, rule in EXTERNAL_RULES.items():
        checked = rule(context, candidate, ledger, observed)
        reasons = [*checked.hard.reasons, *checked.semantic.reasons, *checked.mechanism.reasons]
        if checked.hard.passed and checked.semantic.passed:
            status = "accept"
        elif any("search limit" in reason.lower() or "truncated trace" in reason.lower()
                 for reason in reasons):
            status = "unknown"
        else:
            status = "reject"
        comparison[version] = {"status": status, "reasons": reasons,
                               "supported_granularity": "service" if status == "accept" else None}
    return comparison
