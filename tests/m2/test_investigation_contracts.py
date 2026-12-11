"""Versioned contracts shared by analysis, delivery and workflow routing."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from sre_agent.domain.investigation import (
    AnalysisCompleteness, AnalysisGap, AnalysisRevision, CapabilityCatalog,
    ClaimRef, ConditionAssessment, ContextManifest, EvidenceAnalysis,
    GuideSpec, InvestigationState, ProtectionRequirement,
)
from sre_agent.domain.models import Candidate, RunContext, RunInput


def _scope():
    return RunContext(run_id="r", dataset_snapshot_id="s", software_version="v",
        allowed_services={"front", "app"},
        request=RunInput(alert_service="front", alert="errors",
            window_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
            window_end=datetime(2026, 1, 1, 0, 5, tzinfo=timezone.utc)))


def _claim(revision=1):
    return ClaimRef(claim_id="c1", revision=revision,
        candidate=Candidate(root_cause_entity="app", granularity="entity", status="insufficient_evidence"))


def test_claim_revision_is_explicit_and_round_trips():
    first, later = _claim(), _claim(2)
    assert first.claim_id == later.claim_id and later.revision > first.revision
    assert ClaimRef.model_validate_json(later.model_dump_json()) == later


def test_analysis_revision_rejects_any_missing_or_blank_component():
    complete = {"evidence_revision": "e1", "claim_revision": "c1", "policy_version": "p1"}
    for missing in complete:
        with pytest.raises(ValidationError):
            AnalysisRevision(**{k: v for k, v in complete.items() if k != missing})
        with pytest.raises(ValidationError):
            AnalysisRevision(**(complete | {missing: " "}))


def test_state_accepts_only_four_activities_and_keeps_scope_on_round_trip():
    for activity in ("triage", "specialist", "cross_domain", "finalize"):
        state = InvestigationState(scope=_scope(), activity=activity, active_claims=(_claim(),), budget_ref="budget")
        assert InvestigationState.model_validate_json(state.model_dump_json()) == state
    with pytest.raises(ValidationError):
        InvestigationState(scope=_scope(), activity="override_policy", budget_ref="budget")


def test_protection_requires_content_digest_and_a_specific_field_or_range():
    common = {"evidence_id": "e1", "atomic_group_id": "g1", "content_digest": "a" * 64}
    with pytest.raises(ValidationError):
        ProtectionRequirement(**common)
    with pytest.raises(ValidationError):
        ProtectionRequirement(**(common | {"required_fields": ("content.event",), "content_digest": "short"}))
    field = ProtectionRequirement(**(common | {"required_fields": ("content.event",), "receipt_refs": ("r1",)}))
    excerpt = ProtectionRequirement(**(common | {"text_range": (0, 12)}))
    assert ProtectionRequirement.model_validate_json(field.model_dump_json()) == field
    assert ProtectionRequirement.model_validate_json(excerpt.model_dump_json()) == excerpt


def test_conditions_gaps_and_completeness_keep_unknown_distinct_from_unmet():
    revision = AnalysisRevision(evidence_revision="e", claim_revision="c", policy_version="p")
    analysis = EvidenceAnalysis(revision=revision, claims=(_claim(),),
        conditions=(ConditionAssessment(claim_id="c1", condition="linked", status="unknown"),),
        gaps=(AnalysisGap(claim_id="c1", kind="coverage_unknown", detail="query sampled"),),
        completeness=AnalysisCompleteness(analysis_complete=False,
            unexamined_scope=("other service",), limit_reason="analysis cap"))
    assert EvidenceAnalysis.model_validate_json(analysis.model_dump_json()) == analysis
    assert analysis.conditions[0].status == "unknown"
    with pytest.raises(ValidationError):
        ConditionAssessment(claim_id="c1", condition="linked", status="assumed")
    with pytest.raises(ValidationError):
        AnalysisGap(claim_id="c1", kind="input_omitted", detail="not a source gap")


def test_manifest_catalog_and_guide_are_versioned_and_round_trip():
    revision = AnalysisRevision(evidence_revision="e", claim_revision="c", policy_version="p")
    manifest = ContextManifest(analysis_revision=revision, estimator_version="v1")
    catalog = CapabilityCatalog(version="v1", capabilities=())
    guide = GuideSpec(guide_id="db", version="v1", description="Pool diagnosis",
        source="reviewed-runbook", sha256="b" * 64)
    for value in (manifest, catalog, guide):
        assert type(value).model_validate_json(value.model_dump_json()) == value
