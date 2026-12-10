"""Trusted construction of tools, publication rules and review for one run."""

from dataclasses import dataclass
from typing import Literal

from pydantic import model_validator

from sre_agent.agent.public_validation import (
    validate_external_candidate, validate_external_candidate_v2,
    validate_external_candidate_v3, validate_public_candidate,
)
from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.review import review_candidate, review_external_candidate
from sre_agent.agent.strategies import DynamicStrategy, FixedStrategy
from sre_agent.domain.models import BudgetConfig, Contract, Text
from sre_agent.domain.ports import ToolAction
from sre_agent.tools.registry import ToolRegistry


class RuntimeConfig(Contract):
    version: Literal["legacy-v1", "trace-pairs-v2", "evidence-loop-v1"] = "legacy-v1"
    source_version: Text
    prompt_version: Text
    strategy: Literal["B1", "B2", "B2-ranked", "B2-followup", "B2-dependency", "B2-coverage"]
    budget: BudgetConfig
    fixed_target_service: Text = "database"
    evidence_review: bool = False

    @model_validator(mode="after")
    def validate_version(self):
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


def build_runtime(context, reader, ledger, config: RuntimeConfig, *, runbooks=None,
                  initial_check: ToolAction | None = None) -> RuntimeBundle:
    if reader.source != config.source_version:
        raise ValueError("runtime source differs from the trusted snapshot")
    if context.software_version != config.prompt_version:
        raise ValueError("runtime prompt differs from the trusted context")
    if context.budget != config.budget:
        raise ValueError("runtime budget differs from the trusted context")
    external = reader.source == "ops-lite-telemetry-v1"
    public = reader.public_multimodal
    new = config.version == "evidence-loop-v1"
    directional = config.version in {"trace-pairs-v2", "evidence-loop-v1"}
    if directional and (not external or not public):
        raise ValueError("new runtime requires an authorized external snapshot")
    coverage = config.strategy == "B2-coverage"
    dependencies = coverage or config.strategy == "B2-dependency"
    followup = dependencies or config.strategy == "B2-followup"
    ranked = followup or config.strategy == "B2-ranked"
    tools = ToolRegistry(context, reader, ledger=ledger, runbooks=runbooks,
                         ranked=ranked, followup=followup, semantic_metrics=coverage,
                         trace_pairs_v2=directional)
    if new:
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
    publisher = ReportPublisher(ledger, validator=validator)
    reviewer = None
    if directional or config.evidence_review:
        if external and coverage:
            reviewer = lambda ctx, candidate, results: review_external_candidate(
                ctx, candidate, ledger, results, directional_queries=directional)
        elif not public:
            reviewer = lambda ctx, candidate, results: review_candidate(ctx, candidate, ledger, results)
    if config.strategy == "B1":
        strategy = FixedStrategy(context.request.alert_service if public else config.fixed_target_service,
                                 public=public)
    else:
        if ranked and initial_check is None:
            initial_check = ToolAction(name="rank_metrics", arguments={})
        strategy = DynamicStrategy(initial_check, followup, dependencies, coverage)
    return RuntimeBundle(tools, publisher, reviewer, strategy, rule_version, new)
