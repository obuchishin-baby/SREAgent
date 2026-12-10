import pytest

from sre_agent.agent.budget import BudgetStop, RunBudget
from sre_agent.domain.models import BudgetConfig


def test_action_request_reserves_one_final_input_output_and_request_slot():
    config = BudgetConfig(input_tokens=100, output_tokens=10, total_tokens=200,
                          generation_requests=2, model_timeout_seconds=5)
    budget = RunBudget(config, clock=lambda: 0, started_at=0)
    allowance = budget.allow_model([], input_size=75, reserve_final=True)
    assert allowance.output_tokens == 10
    assert allowance.request_slots == 1
    tight = RunBudget(config.model_copy(update={'total_tokens': 180}), clock=lambda: 0, started_at=0)
    with pytest.raises(BudgetStop, match='final'):
        tight.allow_model([], input_size=75, reserve_final=True)


def test_action_request_reserves_time_for_a_final_model_call():
    now = [0]
    config = BudgetConfig(execution_seconds=20, model_timeout_seconds=10,
                          generation_requests=2)
    budget = RunBudget(config, clock=lambda: now[0], started_at=0)
    now[0] = 11
    with pytest.raises(BudgetStop, match='final'):
        budget.allow_model([], input_size=100, reserve_final=True)
    assert budget.allow_model([], input_size=100).timeout_seconds == 9


def test_action_reserves_tool_timeout_as_well_as_final_request():
    config = BudgetConfig(execution_seconds=36, model_timeout_seconds=30,
                          tool_timeout_seconds=3, generation_requests=2)
    budget = RunBudget(config, clock=lambda: 0, started_at=0)
    assert budget.allow_model([], input_size=100, reserve_final=True).timeout_seconds == 3
    assert budget.can_start_action([])
    late = RunBudget(config, clock=lambda: 4, started_at=0)
    assert not late.can_start_action([])
