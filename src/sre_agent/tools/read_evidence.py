from typing import Self

from pydantic import Field, NonNegativeInt, PositiveInt, model_validator

from sre_agent.domain.models import Contract, RunContext, SourceRecord, Text, ToolResult, ToolStatus
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.traces import redact_parent


class EvidenceQuery(Contract):
    evidence_id: Text
    field_paths: tuple[Text, ...] = ()
    text_range: tuple[NonNegativeInt, NonNegativeInt] | None = None
    max_bytes: PositiveInt = Field(default=8192, le=8192)

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.text_range is not None and self.text_range[1] <= self.text_range[0]:
            raise ValueError("text range end must follow start")
        return self


class EvidenceReadResult(ToolResult):
    actual_field_paths: tuple[Text, ...] = ()
    actual_text_range: tuple[NonNegativeInt, NonNegativeInt] | None = None
    remaining_text_range: tuple[NonNegativeInt, NonNegativeInt] | None = None


def _bounded_text(value: str, query: EvidenceQuery) -> tuple[str, tuple[int, int], tuple[int, int] | None]:
    raw = value.encode("utf-8")
    start, requested_end = query.text_range or (0, len(raw))
    if start >= len(raw) or requested_end > len(raw):
        raise ValueError("text range outside available bytes")
    end = min(requested_end, start + query.max_bytes)
    while end > start:
        try:
            excerpt = raw[start:end].decode("utf-8")
            break
        except UnicodeDecodeError:
            end -= 1
    else:
        raise ValueError("text range cannot contain one complete UTF-8 character")
    if raw[:start].decode("utf-8", errors="ignore").encode("utf-8") != raw[:start]:
        raise ValueError("text range starts inside UTF-8 character")
    remaining = (end, requested_end) if end < requested_end else None
    return excerpt, (start, end), remaining


def read_evidence(ledger: EvidenceLedger, context: RunContext, query: EvidenceQuery) -> ToolResult:
    evidence = ledger.read(context, query.evidence_id)
    if evidence is None:
        return ToolResult(
            status=ToolStatus.REJECTED, source="read_evidence", error="evidence not available to this run",
        )
    record = SourceRecord.model_validate(evidence.model_dump(include=set(SourceRecord.model_fields)))
    if evidence.source.endswith(":traces"):
        record = redact_parent(record, context.allowed_services)
    content = dict(record.content)
    selected = query.field_paths or tuple(f"content.{key}" for key in sorted(content))
    if any(not path.startswith("content.") or path[8:] not in content
           for path in selected):
        return ToolResult(status=ToolStatus.REJECTED, source="read_evidence",
                          error="requested field path is unavailable")
    content = {path[8:]: content[path[8:]] for path in selected}
    actual_range = remaining = None
    text_key = "message" if "message" in content else "text" if "text" in content else None
    if query.text_range is not None and text_key is None:
        return ToolResult(status=ToolStatus.REJECTED, source="read_evidence",
                          error="text range requires a returned text field")
    if text_key is not None and isinstance(content[text_key], str):
        try:
            content[text_key], actual_range, remaining = _bounded_text(content[text_key], query)
        except ValueError as exc:
            return ToolResult(status=ToolStatus.REJECTED, source="read_evidence", error=str(exc))
    record = record.model_copy(update={"content": content})
    return EvidenceReadResult(
        status=ToolStatus.OK, source=evidence.source, records=(record,),
        evidence_ids=(evidence.evidence_id,), query_window=evidence.query_window,
        coverage=evidence.coverage, truncated=evidence.truncated or remaining is not None,
        source_sampled=evidence.source_sampled,
        actual_field_paths=selected, actual_text_range=actual_range,
        remaining_text_range=remaining,
    )
