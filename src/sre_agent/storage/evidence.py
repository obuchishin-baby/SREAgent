from uuid import uuid4

from sre_agent.domain.models import Evidence, RunContext, ToolResult, ToolStatus


class EvidenceLedger:
    def __init__(self):
        self._records: dict[tuple[str, str], Evidence] = {}
        self._source_ids: dict[tuple[str, str, str, str], str] = {}

    def add_result(self, context: RunContext, result: ToolResult) -> tuple[str, ...]:
        window = result.query_window
        if result.status != ToolStatus.OK or window is None:
            return ()
        if window.start < context.request.window_start or window.end > context.request.window_end:
            return ()
        if any(
            record.entity not in context.allowed_services or not record.applies_to(window)
            for record in result.records
        ):
            return ()

        identifiers = []
        for record in result.records:
            key = context.run_id, result.source, record.entity, record.source_record_id
            evidence_id = self._source_ids.get(key)
            if evidence_id is None:
                evidence_id = f"ev-{uuid4().hex}"
                evidence = Evidence(
                    **record.model_dump(), evidence_id=evidence_id, run_id=context.run_id,
                    source=result.source, query_window=window, coverage=result.coverage, truncated=result.truncated,
                )
                self._records[(context.run_id, evidence_id)] = evidence
                self._source_ids[key] = evidence_id
            identifiers.append(evidence_id)
        return tuple(identifiers)

    def read(self, context: RunContext, evidence_id: str) -> Evidence | None:
        evidence = self._records.get((context.run_id, evidence_id))
        if evidence is None or evidence.entity not in context.allowed_services:
            return None
        if (evidence.query_window.start < context.request.window_start
                or evidence.query_window.end > context.request.window_end):
            return None
        return evidence.model_copy(deep=True)
