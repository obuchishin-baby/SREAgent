from importlib.util import find_spec

import pytest

from sre_agent.domain.models import BudgetConfig
from sre_agent.domain.ports import TokenUsage


def test_budget_module_exists():
    assert find_spec("sre_agent.agent.budget") is not None, "unified budget is missing"


def test_deadline_and_token_allowances_charge_all_requests():
    from sre_agent.agent.budget import BudgetStop, RunBudget
    from sre_agent.agent.model import ModelAttempt

    timestamp = [100.0]
    budget = RunBudget(BudgetConfig(
        execution_seconds=10, model_timeout_seconds=30, output_tokens=12,
        generation_requests=2, total_tokens=100,
    ), clock=lambda: timestamp[0])
    allowance = budget.allow_model([], input_size=65)
    assert (allowance.output_tokens, allowance.timeout_seconds, allowance.request_slots) == (12, 10, 2)
    first = ModelAttempt("protocol_error", TokenUsage(input_tokens=70, output_tokens=12), "reported", None)
    allowance = budget.allow_model([first], input_size=15)
    assert allowance.output_tokens == 3 and allowance.request_slots == 1
    with pytest.raises(BudgetStop, match="model_request_limit"):
        budget.allow_model([first, first], input_size=1)
    timestamp[0] = 110
    with pytest.raises(BudgetStop, match="execution_deadline"):
        budget.allow_model([], input_size=1)
    assert budget.finalization_left() == 5


def test_exact_or_unknown_budget_does_not_authorize_more_work():
    from sre_agent.agent.budget import BudgetStop, RunBudget
    from sre_agent.agent.model import ModelAttempt

    budget = RunBudget(BudgetConfig(total_tokens=10))
    with pytest.raises(BudgetStop, match="model_token_limit"):
        budget.allow_model([], input_size=10)
    with pytest.raises(BudgetStop, match="model_usage_unknown"):
        budget.allow_model([ModelAttempt("ok", None, "unknown", None)], input_size=1)


def test_model_repair_rechecks_deadline_and_keeps_first_attempt():
    from sre_agent.agent.budget import BudgetStop, RunBudget
    from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel, RepairingModel

    timestamp = [0.0]
    budget = RunBudget(BudgetConfig(execution_seconds=2), clock=lambda: timestamp[0])
    timeouts = []

    def transport(request, timeout):
        timeouts.append(timeout)
        timestamp[0] = 2.0
        return {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}

    model = RepairingModel(DeepSeekModel(DeepSeekConfig("deepseek-flash", "fake"), transport=transport))
    with pytest.raises(BudgetStop, match="execution_deadline"):
        model.generate([], [], 100, authorize=lambda *_: budget.allow_model(model.attempts, input_size=20))
    assert timeouts == [2.0]
    assert [item.status for item in model.attempts] == ["protocol_error"]
