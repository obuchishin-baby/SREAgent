from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    model_validator,
)


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def as_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(as_utc)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TimeWindow(Contract):
    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class RunInput(Contract):
    alert_service: Text
    alert: Text
    window_start: UtcDatetime
    window_end: UtcDatetime

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        duration = self.window_end - self.window_start
        if not timedelta(0) < duration <= timedelta(minutes=60):
            raise ValueError("window must be positive and at most 60 minutes")
        return self


class BudgetConfig(Contract):
    execution_seconds: PositiveInt = 180
    finalization_seconds: PositiveInt = 5
    lease_seconds: PositiveInt = 240
    generation_requests: PositiveInt = 12
    tool_attempts: PositiveInt = 16
    tool_timeout_seconds: PositiveInt = 3
    model_timeout_seconds: PositiveInt = 30
    input_tokens: PositiveInt = 12_000
    output_tokens: PositiveInt = 1_500
    total_tokens: PositiveInt = 60_000
    tool_record_limit: PositiveInt = 20
    retrieval_top_k: PositiveInt = 5


class RunContext(Contract):
    run_id: Text
    request: RunInput
    dataset_snapshot_id: Text
    allowed_services: frozenset[Text]
    software_version: Text
    knowledge_version: Text | None = None
    budget: BudgetConfig = Field(default_factory=BudgetConfig)

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if self.request.alert_service not in self.allowed_services:
            raise ValueError("alert_service must be in allowed_services")
        return self


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ToolStatus(StrEnum):
    OK = "ok"
    EMPTY = "empty"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    ERROR = "error"
    REJECTED = "rejected"


class Coverage(Contract):
    observed: NonNegativeInt
    expected: NonNegativeInt | None = None
    window: TimeWindow | None = None


class SourceRecord(Contract):
    source_record_id: Text
    entity: Text
    event_time: UtcDatetime | None = None
    validity: TimeWindow | None = None
    content: dict[str, JsonValue]
    original_location: Text

    @model_validator(mode="after")
    def validate_temporal_reference(self) -> Self:
        if (self.event_time is None) == (self.validity is None):
            raise ValueError("exactly one of event_time and validity is required")
        return self

    def applies_to(self, window: TimeWindow) -> bool:
        if self.event_time is not None:
            return window.start <= self.event_time < window.end
        return (
            self.validity is not None
            and self.validity.start < window.end
            and window.start < self.validity.end
        )


class ToolResult(Contract):
    status: ToolStatus
    records: tuple[SourceRecord, ...] = ()
    evidence_ids: tuple[Text, ...] = ()
    source: Text
    query_window: TimeWindow | None = None
    coverage: Coverage | None = None
    truncated: bool = False
    source_sampled: bool = False
    error: Text | None = None


class Evidence(SourceRecord):
    evidence_id: Text
    run_id: Text
    source: Text
    content_digest: Text | None = None
    query_window: TimeWindow
    coverage: Coverage | None = None
    truncated: bool = False
    source_sampled: bool = False


class QueryReceipt(Contract):
    schema_version: int = 2
    receipt_id: Text
    tool_name: Text | None = None
    query_arguments: dict[str, JsonValue] = Field(default_factory=dict)
    status: ToolStatus = ToolStatus.OK
    duration_seconds: float | None = Field(default=None, ge=0)
    source: Text
    query_window: TimeWindow
    evidence_ids: tuple[Text, ...]
    coverage: Coverage | None = None
    truncated: bool = False
    source_sampled: bool = False


class KnowledgeRef(Contract):
    knowledge_ref: Text
    document_id: Text
    version: Text
    section: Text


class Granularity(StrEnum):
    ENTITY = "entity"
    INDICATOR = "indicator"
    MECHANISM = "mechanism"


class DiagnosisStatus(StrEnum):
    SUPPORTED = "supported"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class PropagationEdge(Contract):
    source: Text
    target: Text
    evidence_ids: tuple[Text, ...]


class Candidate(Contract):
    root_cause_entity: Text
    indicator: Text | None = None
    mechanism: Text | None = None
    granularity: Granularity
    status: DiagnosisStatus
    rationale: Text | None = None
    supporting_evidence_ids: tuple[Text, ...] = ()
    counter_evidence_ids: tuple[Text, ...] = ()
    gaps: tuple[Text, ...] = ()
    propagation_edges: tuple[PropagationEdge, ...] = ()

    @model_validator(mode="after")
    def validate_granularity(self) -> Self:
        inferred = (
            Granularity.MECHANISM if self.mechanism
            else Granularity.INDICATOR if self.indicator
            else Granularity.ENTITY
        )
        if inferred != self.granularity:
            raise ValueError("granularity must match the indicator and mechanism fields")
        return self


class Finding(Candidate):
    rank: PositiveInt


class ObservationFact(Contract):
    evidence_id: Text
    source_record_id: Text
    entity: Text
    source: Text
    fact: Text


class InvestigationLimit(Contract):
    kind: Literal["capability", "coverage", "budget", "uncompleted_scope"]
    detail: Text


class FinalReport(Contract):
    alert_summary: Text
    checked_services: tuple[Text, ...]
    findings: tuple[Finding, ...]
    status: DiagnosisStatus
    unresolved_issues: tuple[Text, ...] = ()
    follow_up: tuple[Text, ...] = ()
    knowledge_refs: tuple[KnowledgeRef, ...] = ()
    stop_reason: Text
    workflow_schema_version: Text = "not_recorded"
    observations: tuple[ObservationFact, ...] | Literal["not_recorded"] = "not_recorded"
    investigation_limits: tuple[InvestigationLimit, ...] | Literal["not_recorded"] = "not_recorded"

    @model_validator(mode="after")
    def validate_findings(self) -> Self:
        if len({finding.rank for finding in self.findings}) != len(self.findings):
            raise ValueError("finding rank must be unique")
        has_support = any(finding.status == DiagnosisStatus.SUPPORTED for finding in self.findings)
        if has_support != (self.status == DiagnosisStatus.SUPPORTED):
            raise ValueError("report status must match the findings")
        return self
