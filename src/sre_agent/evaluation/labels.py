from typing import Self

from pydantic import model_validator

from sre_agent.domain.models import Contract, Text


PROTOCOL = "rcaeval-re2-ob-service-indicator-v1"
INDICATORS = {"cpu": "cpu", "mem": "mem", "delay": "latency",
              "loss": "latency", "disk": "diskio", "socket": "socket"}


class CaseLabel(Contract):
    case_id: Text
    group: Text
    service: Text | None
    indicator: Text | None
    indicator_na_reason: Text | None = None
    mechanism: Text | None = None
    answerable: bool | None = None
    semantic_support: tuple[tuple[Text, ...], ...] | None = None

    @model_validator(mode="after")
    def validate_indicator(self) -> Self:
        if self.indicator and (not self.service or not self.indicator.startswith(f"{self.service}_")):
            raise ValueError("indicator must be scoped to the labeled service")
        if bool(self.indicator_na_reason) == bool(self.indicator):
            raise ValueError("provide either an indicator or its N/A reason")
        if self.semantic_support is not None and any(not group for group in self.semantic_support):
            raise ValueError("equivalent evidence groups must be nonempty")
        return self


def canonical_signal(signal: str) -> str:
    return "latency" if signal == "latency-90" else signal


def label_case(case, metric_columns) -> CaseLabel:
    service = case["service"]
    signal = INDICATORS.get(case["fault"])
    target = f"{service}_{signal}" if signal else None
    candidates = set()
    for column in metric_columns:
        entity, separator, metric = column.partition("_")
        if separator and metric != "latency-50":
            candidates.add(f"{entity}_{canonical_signal(metric)}")
    indicator = target if target in candidates else None
    na_reason = None
    if not signal:
        na_reason = "fault has no official metric mapping"
    elif indicator is None:
        na_reason = "official metric is absent from the observable case window"
    return CaseLabel(case_id=case["case_id"], group=case["group"], service=service,
                     indicator=indicator, indicator_na_reason=na_reason)
