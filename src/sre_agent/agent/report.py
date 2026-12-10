from sre_agent.agent.validation import (
    ValidationResult,
    follow_up_for,
    observed_evidence,
    validate_candidate,
)
from sre_agent.domain.investigation import CapabilityCatalog
from sre_agent.domain.models import (Candidate, DiagnosisStatus, FinalReport, Finding,
                                     InvestigationLimit, ObservationFact, RunContext, ToolResult)
from sre_agent.storage.evidence import EvidenceLedger


class ReportPublisher:
    """Publish reports from current run evidence and retain the latest publication audit."""

    def __init__(self, ledger: EvidenceLedger, *, validator=validate_candidate,
                 policy_version: str | None = None, workflow: bool = False,
                 capabilities: CapabilityCatalog | None = None):
        self._ledger = ledger
        self._validator = validator
        self.policy_version = policy_version
        self.workflow = workflow
        self.capabilities = capabilities
        self.raw_candidates: tuple[Candidate, ...] = ()
        self.last_validation: tuple[ValidationResult, ...] = ()
        self.last_report: FinalReport | None = None

    def __call__(
        self, context: RunContext, candidates: tuple[Candidate, ...],
        results: tuple[ToolResult, ...], stop_reason: str,
    ) -> FinalReport:
        """Use the final candidate from the runner's chronological history."""
        return self._publish(context, candidates, candidates[-1:], results, stop_reason)

    def publish_findings(
        self, context: RunContext, candidates: tuple[Candidate, ...],
        results: tuple[ToolResult, ...], stop_reason: str,
    ) -> FinalReport:
        """Validate explicitly supplied independent findings in input rank order."""
        return self._publish(context, candidates, candidates, results, stop_reason)

    def _publish(
        self, context: RunContext, raw: tuple[Candidate, ...], candidates: tuple[Candidate, ...],
        results: tuple[ToolResult, ...], stop_reason: str,
    ) -> FinalReport:
        observed = observed_evidence(self._ledger, context, results)
        validations = tuple(self._validator(context, candidate, self._ledger, observed)
                            for candidate in candidates)
        findings = tuple(
            _finding(candidate, check, rank)
            for rank, (candidate, check) in enumerate(zip(candidates, validations), start=1)
        )
        findings = _describe_concurrent_findings(findings, validations)
        supported = any(finding.status == DiagnosisStatus.SUPPORTED for finding in findings)
        issues = tuple(dict.fromkeys(gap for finding in findings for gap in finding.gaps))
        follow_up = tuple(dict.fromkeys(
            follow_up_for(finding.mechanism) for finding in findings
            if finding.status == DiagnosisStatus.INSUFFICIENT_EVIDENCE or finding.mechanism is None
        ))
        if not findings:
            issues = ("No current candidate was available for validation.",)
            follow_up = (follow_up_for(None),)
        for result in results:
            if result.source.endswith(":metric_details"):
                notes = tuple(
                    f"{record.entity} {record.content['signal']}: {record.content['change_status']}, "
                    f"median {record.content['before']} -> {record.content['after']} ({ref})."
                    for record, ref in zip(result.records, result.evidence_ids)
                )
                follow_up = (*follow_up, *notes)
            if result.source.endswith(":metric_ranking") and result.records and result.evidence_ids:
                lead = result.records[0]
                point = lead.content
                related = ", ".join(point["other_changes"])
                note = (f"Inspect {lead.entity}: {point['signal']} median "
                        f"{point['before']} -> {point['after']} (unit: {point['unit']}, "
                        f"samples: {point['before_count']}/{point['after_count']}, {result.evidence_ids[0]}).")
                if related:
                    note += f" Also changed: {related}. Causal contribution requires further evidence."
                follow_up = (note, *follow_up)
        report = FinalReport(
            alert_summary=context.request.alert,
            checked_services=tuple(sorted({record.entity for record in observed.values()})),
            findings=findings,
            status=DiagnosisStatus.SUPPORTED if supported else DiagnosisStatus.INSUFFICIENT_EVIDENCE,
            unresolved_issues=issues,
            follow_up=follow_up,
            stop_reason=stop_reason,
            **(self._workflow_fields(observed, results, stop_reason, supported, issues)
               if self.workflow else {}),
        )
        self.raw_candidates = raw
        self.last_validation = validations
        self.last_report = report
        return report

    def _workflow_fields(self, observed, results, stop_reason, supported, issues):
        keys = ("signal", "operation", "status", "status_code", "error_type",
                "before", "after", "duration_ms", "latency_ms")
        observations = []
        for evidence_id, record in observed.items():
            detail = ", ".join(f"{key}={str(record.content[key])[:120]}" for key in keys
                               if key in record.content and isinstance(record.content[key],
                                                                         (str, int, float, bool)))
            observations.append(ObservationFact(evidence_id=evidence_id,
                source_record_id=record.source_record_id, entity=record.entity,
                source=record.source, fact=detail or f"observed record {record.source_record_id}"))
        limits = []
        if self.capabilities is not None and "changes" not in {
                capability.name for capability in self.capabilities.capabilities}:
            limits.append(InvestigationLimit(kind="capability", detail="change feed unavailable"))
        if any(result.source_sampled for result in results):
            limits.append(InvestigationLimit(kind="coverage", detail="source sampled"))
        if any(result.truncated for result in results):
            limits.append(InvestigationLimit(kind="coverage", detail="tool results truncated"))
        if any(word in stop_reason for word in ("limit", "deadline", "reserve", "context")):
            limits.append(InvestigationLimit(kind="budget", detail=stop_reason))
        if not supported:
            limits.append(InvestigationLimit(kind="uncompleted_scope",
                detail="; ".join(issues) if issues else "mechanism remains unresolved"))
        return {"workflow_schema_version": "business-report-v1",
                "observations": tuple(observations), "investigation_limits": tuple(limits)}


def _finding(candidate: Candidate, check: ValidationResult, rank: int) -> Finding:
    supported = (candidate.status == DiagnosisStatus.SUPPORTED and check.hard.passed
                 and check.semantic.passed and (candidate.mechanism is None or check.mechanism.passed))
    gaps = (*candidate.gaps, *check.hard.reasons, *check.semantic.reasons, *check.mechanism.reasons)
    if candidate.status == DiagnosisStatus.INSUFFICIENT_EVIDENCE and not gaps:
        gaps = ("The proposed finding was unresolved at the end of the investigation.",)
    elif supported and candidate.mechanism is None:
        gaps += ("The specific mechanism remains unknown.",)
    return Finding(
        rank=rank,
        root_cause_entity=candidate.root_cause_entity,
        indicator=candidate.indicator,
        mechanism=candidate.mechanism,
        granularity=candidate.granularity,
        status=DiagnosisStatus.SUPPORTED if supported else DiagnosisStatus.INSUFFICIENT_EVIDENCE,
        rationale=check.rationale if supported else None,
        supporting_evidence_ids=check.supporting_evidence_ids,
        counter_evidence_ids=check.counter_evidence_ids,
        propagation_edges=check.propagation_edges if supported else (),
        gaps=tuple(dict.fromkeys(gaps)),
    )


def _describe_concurrent_findings(
    findings: tuple[Finding, ...], validations: tuple[ValidationResult, ...],
) -> tuple[Finding, ...]:
    supported = {
        finding.rank: (finding.mechanism, finding.root_cause_entity, check.connection_id)
        for finding, check in zip(findings, validations)
        if finding.status == DiagnosisStatus.SUPPORTED and finding.mechanism and check.connection_id
    }
    concurrent_ranks = {
        rank for rank, (mechanism, entity, connection) in supported.items()
        if any(mechanism != other_mechanism and (entity, connection) != (other_entity, other_connection)
               for other_mechanism, other_entity, other_connection in supported.values())
    }
    return tuple(
        finding.model_copy(update={"rationale": f"{finding.rationale} Concurrent with an independently supported finding."})
        if finding.rank in concurrent_ranks else finding
        for finding in findings
    )
