import pytest


@pytest.mark.parametrize("before,after,expected", [
    ([1]*20, [1]*15+[10]*5, 9),
    ([1]*20, [1]*19+[100], 0),
    ([1]*3, [10]*3, None),
    ([0]*20, [1]*20, None),
])
def test_tail_change_requires_samples_and_resists_isolated_spike(before,after,expected):
    from sre_agent.tools import metric_ranking
    tail_change = getattr(metric_ranking, "tail_change", None)
    assert callable(tail_change), "tail comparison is missing"
    assert tail_change(before,after) == expected
