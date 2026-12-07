import pytest

from sre_agent.evaluation.labels import label_case


@pytest.mark.parametrize(("fault", "signal", "indicator"), [
    ("cpu", "cpu", "checkoutservice_cpu"),
    ("delay", "latency-90", "checkoutservice_latency"),
    ("loss", "latency-90", "checkoutservice_latency"),
    ("disk", "latency-90", None),
    ("disk", "diskio", "checkoutservice_diskio"),
    ("slow_sql", "query_latency_ms", None),
])
def test_public_labels_only_apply_at_observed_official_granularity(fault, signal, indicator):
    label = label_case(
        {"case_id": "public-test-001", "group": "offline-group", "service": "checkoutservice", "fault": fault},
        {"frontend_latency-90", f"checkoutservice_{signal}"},
    )
    assert label.service == "checkoutservice" and label.indicator == indicator
    assert label.mechanism is None and label.answerable is None and label.semantic_support is None
    assert bool(label.indicator_na_reason) == (indicator is None)
