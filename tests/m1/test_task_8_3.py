from decimal import Decimal

import pytest

from sre_agent.evaluation.batch_budget import BatchLedger, BudgetExceeded, Price
from sre_agent.evaluation.isolation import probe_ledger


def test_batch_resumes_without_recharging_existing_slots_and_reserves_unknown_cost(tmp_path):
    path = tmp_path / "batch.sqlite"
    settings = {"model": "deepseek-flash", "slots": ["a:B1", "a:B2", "b:B1"],
                "max_runs": 2, "max_total_cost_usd": "0.04"}
    price = Price(input_per_million="0.3", output_per_million="1.2")
    cap = price.upper_bound(10000, 1000, 4)
    assert cap == Decimal("0.0168")
    with BatchLedger(path, settings) as ledger:
        assert ledger.reserve("a:B1", cap)
        ledger.finish("a:B1", {"status": "failed"}, cost=None)
        assert ledger.reserve("a:B2", cap)
    with BatchLedger(path, settings) as ledger:
        assert not ledger.reserve("a:B1", cap)
        assert not ledger.reserve("a:B2", cap)
        with pytest.raises(BudgetExceeded, match="run"):
            ledger.reserve("b:B1", cap)
        assert ledger.reserved_or_known_cost() == cap * 2
    with pytest.raises(ValueError, match="manifest changed"):
        BatchLedger(path, settings | {"model": "changed"})


def test_budget_stops_before_spend_and_uses_known_price_upper_estimate(tmp_path):
    settings = {"slots": ["a", "b"], "max_runs": 2, "max_total_cost_usd": "0.02"}
    with BatchLedger(tmp_path / "batch.sqlite", settings) as ledger:
        assert ledger.reserve("a", Decimal("0.0168"))
        with pytest.raises(BudgetExceeded, match="cost"):
            ledger.reserve("b", Decimal("0.0168"))
        ledger.finish("a", {"status": "completed"}, cost=Decimal("0.0032"))
        assert ledger.reserve("b", Decimal("0.0168"))
        assert ledger.reserved_or_known_cost() == Decimal("0.02")


def test_mount_probe_exercises_a_throwaway_ledger_not_the_formal_batch(tmp_path):
    formal = tmp_path / "batch.sqlite"
    formal.write_bytes(b"existing ledger must not be opened")
    assert probe_ledger(tmp_path)
    assert list(tmp_path.iterdir()) == [formal]
    assert formal.read_bytes() == b"existing ledger must not be opened"
