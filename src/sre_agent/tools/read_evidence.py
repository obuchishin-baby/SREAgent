from sre_agent.domain.models import Contract, RunContext, SourceRecord, Text, ToolResult, ToolStatus
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.traces import redact_parent


class EvidenceQuery(Contract):
    evidence_id: Text


def read_evidence(ledger: EvidenceLedger, context: RunContext, query: EvidenceQuery) -> ToolResult:
    evidence = ledger.read(context, query.evidence_id)
    if evidence is None:
        return ToolResult(
            status=ToolStatus.REJECTED, source="read_evidence", error="evidence not available to this run",
        )
    record = SourceRecord.model_validate(evidence.model_dump(include=set(SourceRecord.model_fields)))
    if evidence.source.endswith(":traces"):
        record = redact_parent(record, context.allowed_services)
    return ToolResult(
        status=ToolStatus.OK, source=evidence.source, records=(record,),
        evidence_ids=(evidence.evidence_id,), query_window=evidence.query_window,
        coverage=evidence.coverage, truncated=evidence.truncated,
        source_sampled=evidence.source_sampled,
    )
