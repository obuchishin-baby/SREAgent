"""One rule bundle for opt-in review and final publication."""

from dataclasses import dataclass, replace
from typing import Callable
from functools import partial

from sre_agent.agent.evidence_analysis import POLICY_VERSION, analyze
from sre_agent.agent.public_validation import validate_external_candidate_v3, validate_external_candidate_v4
from sre_agent.agent.validation import CheckResult, ValidationResult, validate_candidate
from sre_agent.domain.investigation import ClaimRef, EvidenceAnalysis
from sre_agent.domain.models import Candidate, RunContext
from sre_agent.storage.evidence import EvidenceLedger


BLOCKING_GAPS = frozenset({
    "citation_missing", "observation_missing", "coverage_unknown",
    "association_ambiguous", "contradiction", "policy_not_applicable",
})


@dataclass(frozen=True)
class PolicyBundle:
    version: str
    applicable_prompt_prefixes: tuple[str, ...]
    condition_selectors: tuple[str, ...]
    validator: Callable


def _validate_current(context: RunContext, candidate: Candidate, ledger: EvidenceLedger,
                      observed, *, policy_version=POLICY_VERSION) -> ValidationResult:
    external = validate_external_candidate_v3 if policy_version == "business-policy-v1" else validate_external_candidate_v4
    base = (external if context.software_version.startswith("ops-lite-")
            else validate_candidate)(context, candidate, ledger, observed)
    claim = ClaimRef(claim_id="publication", revision=1, candidate=candidate)
    analysis = analyze(context, (claim,), ledger, policy_version=policy_version)
    blocking = tuple(gap for gap in analysis.gaps if gap.kind in BLOCKING_GAPS)
    if not blocking:
        return base
    reasons = tuple(f"{gap.kind}: {gap.detail}" for gap in blocking)
    counters = tuple(dict.fromkeys((*base.counter_evidence_ids,
        *(ref for gap in blocking if gap.kind == "contradiction" for ref in gap.evidence_refs))))
    return replace(base, semantic=CheckResult(False, (*base.semantic.reasons, *reasons)),
                   counter_evidence_ids=counters)


def build_policy_bundle(version: str) -> PolicyBundle:
    if version not in {"business-policy-v1", POLICY_VERSION}:
        raise ValueError("unknown business policy version")
    return PolicyBundle(version=version, applicable_prompt_prefixes=("ops-lite-", "local-lab-"),
        condition_selectors=("reference_integrity", "policy_semantics"),
        validator=partial(_validate_current, policy_version=version))


def review_with_policy(context: RunContext, claim: ClaimRef, analysis: EvidenceAnalysis,
                       policy: PolicyBundle) -> dict:
    if analysis.revision.policy_version != policy.version:
        raise ValueError("stale policy analysis")
    if claim not in analysis.claims:
        raise ValueError("stale claim analysis")
    applicable = any(context.software_version.startswith(prefix)
                     for prefix in policy.applicable_prompt_prefixes)
    blocking = tuple(gap for gap in analysis.gaps
                     if gap.claim_id == claim.claim_id and gap.kind in BLOCKING_GAPS)
    conditions = tuple(condition for condition in analysis.conditions
                       if condition.claim_id == claim.claim_id
                       and condition.condition in policy.condition_selectors)
    supported = (applicable and analysis.completeness.analysis_complete and not blocking
                 and len(conditions) == len(policy.condition_selectors)
                 and all(condition.status == "met" for condition in conditions))
    issues = [{"code": gap.kind, "detail": gap.detail,
               "evidence_ids": list(gap.evidence_refs)} for gap in blocking]
    if not applicable:
        issues.append({"code": "policy_not_applicable",
                       "detail": "no applicable policy for this prompt version", "evidence_ids": []})
    return {"rule_version": policy.version, "claim_id": claim.claim_id,
            "status": "supported" if supported else "unsupported",
            "conditions": [condition.model_dump(mode="json") for condition in conditions],
            "issues": issues,
            "action": None if supported else "resolve_or_abstain"}
