from typing import Self

from pydantic import model_validator
from pydantic import Field

from sre_agent.domain.models import Contract, RunContext, Text, TimeWindow, UtcDatetime


class SnapshotQuery(Contract):
    service: Text
    window_start: UtcDatetime
    window_end: UtcDatetime

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.window_end <= self.window_start:
            raise ValueError("window_end must be after window_start")
        return self

    def window(self) -> TimeWindow:
        return TimeWindow(start=self.window_start, end=self.window_end)


class MetricsQuery(SnapshotQuery):
    signal: Text | None = None
    dimensions: dict[str, str | int | float | bool] | None = Field(
        default=None, description="Partial metric labels, including nested dimensions and legacy pool_id/database_id/query_id/connection_id fields.")


class LogsQuery(SnapshotQuery):
    event: Text | None = None


class DiagnosticsQuery(SnapshotQuery):
    query_id: Text | None = None


def rejection_reason(context: RunContext, query: SnapshotQuery) -> str | None:
    if query.service not in context.allowed_services:
        return "service outside authorized scope"
    if query.window_start < context.request.window_start or query.window_end > context.request.window_end:
        return "window outside authorized scope"
    return None
