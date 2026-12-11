"""Analyze only acquired, authorized evidence for versioned claims."""

from hashlib import sha256
import json

from sre_agent.agent.public_validation import _linked, validate_external_candidate_v3, validate_external_candidate_v4
from sre_agent.agent.trace_groups import assemble_trace_groups
from sre_agent.agent.validation import observed_evidence, validate_candidate
from sre_agent.domain.investigation import (
    AnalysisCompleteness, AnalysisGap, AnalysisRevision, ClaimRef,
    ConditionAssessment, EvidenceAnalysis, EvidenceGroup, ProtectionRequirement,
)
from sre_agent.domain.models import RunContext, SourceRecord, TimeWindow, ToolResult
from sre_agent.storage.evidence import EvidenceLedger


POLICY_VERSION = "business-policy-v2"
MAX_ANALYSIS_RECORDS = 128
_TRACE_FIELDS = (
    "source_record_id", "entity", "event_time", "content.phase", "content.trace_id",
    "content.span_id", "content.parent_span_id", "content.parent_service",
    "content.span_name", "content.status_code",
)


def _digest(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def current_revisions(scope: RunContext, claims: tuple[ClaimRef, ...],
                      ledger: EvidenceLedger) -> tuple[str, str]:
    """Bind analysis to receipt coverage and content, even when IDs stay stable."""
    receipts = ledger.all_receipts(scope)
    records = {ref: record.model_dump(mode="json") for receipt in receipts
               for ref in receipt.evidence_ids if (record := ledger.read(scope, ref)) is not None}
    evidence_revision = _digest({
        "records": sorted(records.items()),
        "receipts": sorted((receipt.model_dump(mode="json") for receipt in receipts),
                           key=lambda value: value["receipt_id"]),
    })
    claim_revision = _digest(sorted((claim.model_dump(mode="json") for claim in claims),
                                  key=lambda value: (value["claim_id"], value["revision"])))
    return evidence_revision, claim_revision


def analysis_is_current(analysis: EvidenceAnalysis, *, evidence_revision: str,
                        claim_revision: str, policy_version: str) -> bool:
    return analysis.revision == AnalysisRevision(evidence_revision=evidence_revision,
        claim_revision=claim_revision, policy_version=policy_version)


def _results(scope: RunContext, ledger: EvidenceLedger, allowed_refs: set[str]) -> tuple[ToolResult, ...]:
    results = []
    for receipt in ledger.all_receipts(scope):
        refs = tuple(ref for ref in receipt.evidence_ids if ref in allowed_refs)
        records = tuple(SourceRecord.model_validate(ledger.read(scope, ref).model_dump(
            include=set(SourceRecord.model_fields))) for ref in refs)
        results.append(ToolResult(status=receipt.status, source=receipt.source,
            query_window=receipt.query_window, coverage=receipt.coverage,
            truncated=receipt.truncated, source_sampled=receipt.source_sampled,
            evidence_ids=refs, records=records))
    return tuple(results)


def _requirement(scope: RunContext, ledger: EvidenceLedger, ref: str,
                 group_id: str) -> ProtectionRequirement:
    record = ledger.read(scope, ref)
    fields = _TRACE_FIELDS if record.source.endswith(":traces") else (
        "source_record_id", "entity", "event_time" if record.event_time else "validity",
        *(f"content.{key}" for key in sorted(record.content)),
    )
    return ProtectionRequirement(evidence_id=ref, required_fields=fields,
        receipt_refs=tuple(receipt.receipt_id for receipt in ledger.receipts_for(scope, ref)),
        atomic_group_id=group_id, content_digest=record.content_digest or _digest(
            record.model_dump(include=set(SourceRecord.model_fields), mode="json")))


def _condition(claim_id: str, name: str, passed) -> ConditionAssessment:
    return ConditionAssessment(claim_id=claim_id, condition=name,
        status="unknown" if passed is None else "met" if passed else "unmet")


def analyze(scope: RunContext, claims: tuple[ClaimRef, ...], ledger: EvidenceLedger,
            *, policy_version: str) -> EvidenceAnalysis:
    if policy_version not in {"business-policy-v1", POLICY_VERSION}:
        raise ValueError("unknown policy version for evidence analysis")
    evidence_revision, claim_revision = current_revisions(scope, claims, ledger)
    revision = AnalysisRevision(evidence_revision=evidence_revision,
        claim_revision=claim_revision, policy_version=policy_version)
    all_refs = sorted({ref for receipt in ledger.all_receipts(scope) for ref in receipt.evidence_ids
                       if ledger.read(scope, ref) is not None})
    selected = set(all_refs[:MAX_ANALYSIS_RECORDS])
    complete = len(all_refs) <= MAX_ANALYSIS_RECORDS
    results = _results(scope, ledger, selected)
    observed = observed_evidence(ledger, scope, results)
    # Discovery is grounded in acquired links, even before there is a candidate.
    links = set()
    rows = tuple(observed.values())
    for record in rows:
        if record.source.endswith(":dependencies"):
            caller, callee = record.content.get("caller"), record.content.get("callee")
            if (caller in scope.allowed_services and callee in scope.allowed_services
                    and record.entity == callee and record.content.get("source_record_ids")):
                links.add((caller, callee))
        if record.source.endswith(":traces"):
            for child in rows:
                if child.source.endswith(":traces") and _linked(record, child):
                    links.add((record.entity, child.entity))
    related = {scope.request.alert_service}
    for _ in range(len(scope.allowed_services)):
        expanded = related | {target for source, target in links if source in related}
        if expanded == related:
            break
        related = expanded
    groups, requirements, conditions, gaps = [], [], [], []
    claim_window = TimeWindow(start=scope.request.window_start, end=scope.request.window_end)
    for claim in claims:
        candidate = claim.candidate
        if candidate.mechanism and scope.software_version.startswith("ops-lite-"):
            gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="policy_not_applicable",
                detail="external error-path evidence cannot establish a precise mechanism"))
        if not candidate.propagation_edges and candidate.root_cause_entity != scope.request.alert_service:
            gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="observation_missing",
                detail="no authorized propagation edge supplied"))
        for edge_index, edge in enumerate(candidate.propagation_edges):
            if edge.source not in scope.allowed_services or edge.target not in scope.allowed_services:
                gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="observation_missing",
                    detail="candidate propagation endpoint outside authorized scope"))
                continue
            assembly = assemble_trace_groups(scope, ledger, results,
                caller=edge.target, callee=edge.source, explicit_phases=policy_version != "business-policy-v1")
            if policy_version != "business-policy-v1" and not any(group.complete for group in assembly.groups):
                gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="coverage_unknown",
                    detail="explicit baseline/incident phase evidence is missing or conflicting"))
            if assembly.ambiguous_refs:
                gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="association_ambiguous",
                    detail="multiple records share a trace/span association",
                    evidence_refs=assembly.ambiguous_refs))
            first_complete = None
            for group in assembly.groups:
                group_id = f"{claim.claim_id}:edge:{edge_index}:{group.caller_operation}:{group.callee_operation}"
                refs = tuple(dict.fromkeys(ref for role in group.roles.values() for ref in role))
                receipt_refs = tuple(sorted({item for ids in group.receipt_ids.values() for item in ids}))
                groups.append(EvidenceGroup(group_id=group_id, claim_id=claim.claim_id,
                    role="support", evidence_refs=refs, receipt_refs=receipt_refs,
                    roles=group.roles, receipt_ids=group.receipt_ids, atomic=group.complete,
                    equivalent_to=first_complete if group.complete else None))
                if group.complete and first_complete is None:
                    first_complete = group_id
                for ref in refs:
                    requirements.append(_requirement(scope, ledger, ref, group_id))
                if group.complete:
                    uncited = tuple(ref for ref in refs if ref not in candidate.supporting_evidence_ids
                                    or ref not in edge.evidence_ids)
                    if uncited:
                        gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="citation_missing",
                            detail="acquired linked witness is not fully cited", evidence_refs=uncited))
                    uncovered = tuple(ref for ref in refs
                                      if not ledger.has_complete_query(scope, ref, claim_window))
                    if uncovered:
                        gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="coverage_unknown",
                            detail="linked witness lacks complete query coverage", evidence_refs=uncovered))
                for phase in ("normal", "incident"):
                    missing = f"{phase}_pair_missing" in group.gaps
                    conditions.append(_condition(claim.claim_id,
                        f"edge:{edge_index}:{phase}_pair", None if missing else True))
                    if missing:
                        gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="observation_missing",
                            detail=f"{phase} linked pair missing", evidence_refs=refs))
            if not assembly.groups:
                gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="observation_missing",
                    detail="no linked trace group found"))
                conditions.append(_condition(claim.claim_id, f"edge:{edge_index}:linked_pairs", None))
        downstream_conflicts = set()
        if scope.software_version.startswith("ops-lite-"):
            roots = (record for record in observed.values()
                     if record.entity == candidate.root_cause_entity)
            for root in roots:
                downstream_conflicts.update(ref for ref, record in observed.items()
                    if _linked(root, record)
                    and str(record.content.get("status_code")).lower() in {"error", "2"})
        for ref in dict.fromkeys((*candidate.counter_evidence_ids, *sorted(downstream_conflicts))):
            if ref not in selected or ledger.read(scope, ref) is None:
                gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="observation_missing",
                    detail="cited counterevidence not acquired", evidence_refs=(ref,)))
                continue
            group_id = f"{claim.claim_id}:rebuttal:{ref}"
            receipt_refs = tuple(receipt.receipt_id for receipt in ledger.receipts_for(scope, ref))
            groups.append(EvidenceGroup(group_id=group_id, claim_id=claim.claim_id,
                role="rebuttal", evidence_refs=(ref,), receipt_refs=receipt_refs))
            requirements.append(_requirement(scope, ledger, ref, group_id))
            gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="contradiction",
                detail="acquired failing downstream or cited counterevidence remains applicable",
                evidence_refs=(ref,)))
        if complete:
            external = validate_external_candidate_v3 if policy_version == "business-policy-v1" else validate_external_candidate_v4
            validator = (external if scope.software_version.startswith("ops-lite-")
                         else validate_candidate)
            checked = validator(scope, candidate, ledger, observed)
            conditions.extend((_condition(claim.claim_id, "reference_integrity", checked.hard.passed),
                               _condition(claim.claim_id, "policy_semantics", checked.semantic.passed)))
        else:
            conditions.append(_condition(claim.claim_id, "policy_semantics", None))
            gaps.append(AnalysisGap(claim_id=claim.claim_id, kind="coverage_unknown",
                detail="analysis record limit reached"))
    return EvidenceAnalysis(revision=revision, claims=claims, related_entities=tuple(sorted(related)),
        related_links=tuple(sorted((source, target) for source, target in links if source in related)),
        groups=tuple(groups),
        requirements=tuple(requirements), conditions=tuple(conditions), gaps=tuple(gaps),
        completeness=AnalysisCompleteness(analysis_complete=complete,
            unexamined_scope=(f"{len(all_refs) - MAX_ANALYSIS_RECORDS} acquired records",) if not complete else (),
            limit_reason="analysis record limit reached" if not complete else None))
