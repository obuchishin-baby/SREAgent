"""Trusted construction of tools, publication rules and review for one run."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import model_validator

from sre_agent.agent.public_validation import (
    validate_external_candidate, validate_external_candidate_v2,
    validate_external_candidate_v3, validate_public_candidate,
)
from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.review import review_candidate, review_external_candidate
from sre_agent.agent.evidence_analysis import POLICY_VERSION, analyze
from sre_agent.agent.policy import PolicyBundle, build_policy_bundle, review_with_policy
from sre_agent.agent.context import COUNTER_VERSION
from sre_agent.agent.strategies import DynamicStrategy, FixedStrategy
from sre_agent.domain.models import BudgetConfig, Contract, Text
from sre_agent.domain.investigation import CapabilityCatalog, ClaimRef, InvestigationState
from sre_agent.domain.ports import ToolAction
from sre_agent.tools.registry import ToolRegistry
from sre_agent.knowledge.guides import GuideCatalog


class RuntimeConfig(Contract):
    version: Literal["legacy-v1", "trace-pairs-v2", "evidence-loop-v1", "business-investigation-v1"] = "legacy-v1"
    source_version: Text
    prompt_version: Text
    strategy: Literal["B1", "B2", "B2-ranked", "B2-followup", "B2-dependency", "B2-coverage"]
    budget: BudgetConfig
    fixed_target_service: Text = "database"
    evidence_review: bool = False
    review_policy_version: Text | None = None
    publish_policy_version: Text | None = None
    guide_mode: Literal["off", "reviewed"] | None = None
    schedule: Literal["workflow", "B2-baseline"] | None = None

    @model_validator(mode="after")
    def validate_version(self):
        if self.schedule is not None and self.version != "business-investigation-v1":
            raise ValueError("schedule comparison requires business runtime")
        if self.version in {"trace-pairs-v2", "evidence-loop-v1"} and (
                self.source_version != "ops-lite-telemetry-v1"
                or self.strategy != "B2-coverage"):
            raise ValueError("directional runtime requires the external source and coverage strategy")
        return self


@dataclass(frozen=True)
class RuntimeBundle:
    tools: ToolRegistry
    publisher: ReportPublisher
    reviewer: object | None
    strategy: FixedStrategy | DynamicStrategy
    rule_version: str
    record_model_inputs: bool
    policy: PolicyBundle | None = None
    capabilities: CapabilityCatalog | None = None
    guide_catalog: GuideCatalog | None = None
    protected_context: bool = False
    estimator_version: str | None = None
    workflow_enabled: bool = False

    def runner_kwargs(self, context, ledger) -> dict:
        options = {"reviewer": self.reviewer, "record_model_inputs": self.record_model_inputs}
        if self.protected_context:
            options.update(protected_context=True, evidence_ledger=ledger,
                           policy_version=self.policy.version if self.policy else POLICY_VERSION)
        if self.workflow_enabled:
            options.update(
                workflow_state=InvestigationState(scope=context, activity="triage",
                    budget_ref=context.run_id), capabilities=self.capabilities,
                guide_catalog=self.guide_catalog)
        return options


def build_runtime(context, reader, ledger, config: RuntimeConfig, *, runbooks=None,
                  initial_check: ToolAction | None = None,
                  guide_root: Path | None = None) -> RuntimeBundle:
    if reader.source != config.source_version:
        raise ValueError("runtime source differs from the trusted snapshot")
    if context.software_version != config.prompt_version:
        raise ValueError("runtime prompt differs from the trusted context")
    if context.budget != config.budget:
        raise ValueError("runtime budget differs from the trusted context")
    external = reader.source == "ops-lite-telemetry-v1"
    public = reader.public_multimodal
    new = config.version == "evidence-loop-v1"
    business = config.version == "business-investigation-v1"
    if config.guide_mode == "reviewed" and not business:
        raise ValueError("reviewed guides require the business runtime")
    guide_catalog = None
    if business and config.guide_mode == "reviewed":
        guide_catalog = GuideCatalog(guide_root or Path(__file__).resolve().parents[3]
                                     / "knowledge/guides")
        if guide_catalog.version != "business-guides-v1":
            raise ValueError("business guide version differs from pinned catalog")
    directional = config.version in {"trace-pairs-v2", "evidence-loop-v1"} or (business and external)
    if directional and (not external or not public):
        raise ValueError("new runtime requires an authorized external snapshot")
    coverage = config.strategy == "B2-coverage"
    dependencies = coverage or config.strategy == "B2-dependency"
    followup = dependencies or config.strategy == "B2-followup"
    ranked = followup or config.strategy == "B2-ranked"
    tools = ToolRegistry(context, reader, ledger=ledger, runbooks=runbooks,
                         ranked=ranked, followup=followup, semantic_metrics=coverage,
                         trace_pairs_v2=directional, guide_catalog=guide_catalog)
    capabilities = CapabilityCatalog.from_runtime(context, tools, reader) if business else None
    policy = None
    if business:
        review_version = config.review_policy_version or POLICY_VERSION
        publish_version = config.publish_policy_version or POLICY_VERSION
        if review_version != publish_version:
            raise ValueError("review and publication policy versions differ")
        policy = build_policy_bundle(review_version)
        validator, rule_version = policy.validator, policy.version
    elif new:
        validator, rule_version = validate_external_candidate_v3, "external-error-path-v3"
    elif directional:
        validator, rule_version = validate_external_candidate_v2, "external-error-path-v2"
    elif external and coverage:
        validator, rule_version = validate_external_candidate, "external-error-path-v1"
    elif public:
        validator, rule_version = validate_public_candidate, "public-latency-v1"
    else:
        from sre_agent.agent.validation import validate_candidate
        validator, rule_version = validate_candidate, "local-evidence-v1"
    publisher = ReportPublisher(ledger, validator=validator,
                                policy_version=policy.version if policy else None,
                                workflow=business, capabilities=capabilities)
    reviewer = None
    if business:
        def reviewer(ctx, candidate, results):
            claim = ClaimRef(claim_id="runtime-candidate", revision=1, candidate=candidate)
            analysis = analyze(ctx, (claim,), ledger, policy_version=policy.version)
            return review_with_policy(ctx, claim, analysis, policy)
    elif directional or config.evidence_review:
        if external and coverage:
            reviewer = lambda ctx, candidate, results: review_external_candidate(
                ctx, candidate, ledger, results, directional_queries=directional)
        elif not public:
            reviewer = lambda ctx, candidate, results: review_candidate(ctx, candidate, ledger, results)
    if config.strategy == "B1":
        strategy = FixedStrategy(context.request.alert_service if public else config.fixed_target_service,
                                 public=public)
    else:
        if business and config.schedule != "B2-baseline":
            initial_check = None
        if ranked and initial_check is None and (not business or config.schedule == "B2-baseline"):
            initial_check = ToolAction(name="rank_metrics", arguments={})
        strategy = DynamicStrategy(initial_check, followup, dependencies, coverage)
    return RuntimeBundle(tools, publisher, reviewer, strategy, rule_version,
                         new or business, policy, capabilities, guide_catalog,
                         business, COUNTER_VERSION if business else None,
                         business and config.schedule != "B2-baseline")
