"""Versioned contracts for the opt-in business investigation workflow."""

from typing import Literal, Self

from pydantic import Field, JsonValue, NonNegativeInt, PositiveInt, model_validator

from .models import Candidate, Contract, RunContext, Text, TimeWindow


ConditionStatus = Literal["met", "unmet", "unknown", "not_applicable"]
GapKind = Literal[
    "citation_missing", "observation_missing", "coverage_unknown",
    "association_ambiguous", "contradiction", "capability_unavailable",
    "policy_not_applicable",
]
Activity = Literal["triage", "specialist", "cross_domain", "finalize"]


def _sha256(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)


class ClaimRef(Contract):
    claim_id: Text
    revision: PositiveInt
    candidate: Candidate


class AnalysisRevision(Contract):
    evidence_revision: Text
    claim_revision: Text
    policy_version: Text


class ConditionAssessment(Contract):
    claim_id: Text
    condition: Text
    status: ConditionStatus
    evidence_refs: tuple[Text, ...] = ()


class AnalysisGap(Contract):
    claim_id: Text
    kind: GapKind
    detail: Text
    evidence_refs: tuple[Text, ...] = ()


class AnalysisCompleteness(Contract):
    analysis_complete: bool = True
    unexamined_scope: tuple[Text, ...] = ()
    limit_reason: Text | None = None


class EvidenceGroup(Contract):
    group_id: Text
    claim_id: Text
    role: Literal["support", "rebuttal", "background"]
    evidence_refs: tuple[Text, ...]
    receipt_refs: tuple[Text, ...] = ()
    roles: dict[Text, tuple[Text, ...]] = Field(default_factory=dict)
    receipt_ids: dict[Text, tuple[Text, ...]] = Field(default_factory=dict)
    atomic: bool = True
    equivalent_to: Text | None = None


class ProtectionRequirement(Contract):
    evidence_id: Text
    required_fields: tuple[Text, ...] = ()
    text_range: tuple[NonNegativeInt, NonNegativeInt] | None = None
    receipt_refs: tuple[Text, ...] = ()
    atomic_group_id: Text
    content_digest: Text

    @model_validator(mode="after")
    def validate_protection(self) -> Self:
        if not self.required_fields and self.text_range is None:
            raise ValueError("protection needs a field path or text range")
        if self.text_range is not None and self.text_range[1] <= self.text_range[0]:
            raise ValueError("text range end must follow start")
        if not _sha256(self.content_digest):
            raise ValueError("content digest must be lowercase SHA-256")
        return self


class EvidenceAnalysis(Contract):
    revision: AnalysisRevision
    claims: tuple[ClaimRef, ...]
    related_entities: tuple[Text, ...] = ()
    related_links: tuple[tuple[Text, Text], ...] = ()
    groups: tuple[EvidenceGroup, ...] = ()
    requirements: tuple[ProtectionRequirement, ...] = ()
    conditions: tuple[ConditionAssessment, ...] = ()
    gaps: tuple[AnalysisGap, ...] = ()
    completeness: AnalysisCompleteness = Field(default_factory=AnalysisCompleteness)


class DeliveryRecord(Contract):
    evidence_id: Text
    required_fields: tuple[Text, ...] = ()
    text_range: tuple[NonNegativeInt, NonNegativeInt] | None = None
    receipt_refs: tuple[Text, ...] = ()
    atomic_group_id: Text
    content_digest: Text
    field_values: dict[str, JsonValue] = Field(default_factory=dict)
    text_excerpt_digest: Text | None = None


class OmissionRecord(Contract):
    evidence_id: Text
    reason: Literal["context_omitted", "source_sampled", "tool_truncated", "unavailable"]
    fields: tuple[Text, ...] = ()


class ContextManifest(Contract):
    version: Text = "context-manifest-v1"
    analysis_revision: AnalysisRevision
    estimator_version: Text
    delivered: tuple[DeliveryRecord, ...] = ()
    required: tuple[ProtectionRequirement, ...] = ()
    omitted: tuple[OmissionRecord, ...] = ()
    guides_included: tuple[Text, ...] = ()
    request_id: Text | None = None
    payload_digest: Text | None = None


class ContextPackage(Contract):
    messages: tuple[dict[str, JsonValue], ...]
    manifest: ContextManifest
    estimated_usage: NonNegativeInt


class ContextBlocked(Contract):
    reason: Text
    unsatisfied_requirements: tuple[ProtectionRequirement, ...]
    suggested_scope: tuple[Text, ...] = ()


class CheckRecord(Contract):
    check_key: Text
    purpose: Text
    status: Text
    gain: bool = False


class InvestigationState(Contract):
    scope: RunContext
    activity: Activity
    active_claims: tuple[ClaimRef, ...] = ()
    deferred_claims: tuple[ClaimRef, ...] = ()
    guide_progress: dict[Text, Text] = Field(default_factory=dict)
    checks: tuple[CheckRecord, ...] = ()
    analysis_ref: AnalysisRevision | None = None
    pending_deliveries: tuple[ProtectionRequirement, ...] = ()
    budget_ref: Text

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if len(self.active_claims) > 3:
            raise ValueError("at most three active claims")
        if len(self.guide_progress) > 2:
            raise ValueError("at most two loaded guides")
        return self


class Capability(Contract):
    name: Text
    tool_name: Text
    tool_version: Text
    data_source: Text
    fields: tuple[Text, ...] = ()
    entities: tuple[Text, ...] = ()
    windows: tuple[TimeWindow, ...] = ()
    limitations: tuple[Text, ...] = ()


class CapabilityCatalog(Contract):
    version: Text
    capabilities: tuple[Capability, ...]

    @classmethod
    def from_runtime(cls, context: RunContext, tools, reader) -> "CapabilityCatalog":
        return cls(version="runtime-capabilities-v1",
                   capabilities=tools.capability_entries(context, reader))


class GuideStep(Contract):
    step_id: Text
    instruction: Text
    required_capabilities: tuple[Text, ...] = ()
    optional: bool = False
    completion_rule: Literal["observation", "linked_comparison", "advisory"] = "advisory"


class GuideBranch(Contract):
    condition: Text
    next_step_id: Text


class GuideSpec(Contract):
    guide_id: Text
    version: Text
    description: Text
    source: Text
    sha256: Text
    applicable_services: tuple[Text, ...] = ()
    required_capabilities: tuple[Text, ...] = ()
    optional_capabilities: tuple[Text, ...] = ()
    steps: tuple[GuideStep, ...] = ()
    branches: tuple[GuideBranch, ...] = ()
    stop_conditions: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def validate_digest(self) -> Self:
        if not _sha256(self.sha256):
            raise ValueError("guide digest must be lowercase SHA-256")
        return self
