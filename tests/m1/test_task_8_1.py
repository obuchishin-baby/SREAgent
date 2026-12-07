from sre_agent.agent.strategies import FixedStrategy
from sre_agent.domain.models import RunContext, RunInput


def test_public_b1_has_fixed_multimodal_checks_for_authorized_services():
    context = RunContext(
        run_id="test", dataset_snapshot_id="public-test-001", software_version="test",
        allowed_services=("frontend", "cartservice"),
        request=RunInput(alert_service="frontend", alert="public alert",
                         window_start="2024-01-01T00:00:00Z", window_end="2024-01-01T00:02:00Z"),
    )
    checks = FixedStrategy("frontend", public=True).checks(context)
    assert [(check.name, check.arguments["service"]) for check in checks] == [
        ("get_topology", "frontend"), ("query_metrics", "frontend"),
        ("search_logs", "cartservice"), ("query_traces", "cartservice"),
        ("search_logs", "frontend"), ("query_traces", "frontend"),
    ]
    assert checks[1].arguments["signal"] == "latency-90"


def test_baro_protocol_normalizes_metric_rank_and_drops_disallowed_entities():
    import pytest
    from sre_agent.evaluation.baselines import baro_ranks

    assert baro_ranks(
        {"ranks": ["frontend_latency-90", "frontend_latency-50", "unknown_cpu", "frontend_cpu"]},
        {"frontend"},
    ) == ("frontend_latency", "frontend_cpu")
    with pytest.raises(ValueError):
        baro_ranks({"ranks": "frontend_cpu"}, {"frontend"})
