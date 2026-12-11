from collections.abc import Sequence
from dataclasses import dataclass
from time import monotonic

from sre_agent.domain.models import BudgetConfig

from .model import ModelAttempt


class BudgetStop(Exception):
    pass


@dataclass(frozen=True)
class ModelAllowance:
    output_tokens: int
    timeout_seconds: float
    request_slots: int


class RunBudget:
    def __init__(self, config: BudgetConfig, *, clock=monotonic, started_at=None):
        self.config = config
        self.clock = clock
        self.deadline = (clock() if started_at is None else started_at) + config.execution_seconds
        self.finalization_deadline = self.deadline + config.finalization_seconds

    def execution_left(self) -> float:
        left = self.deadline - self.clock()
        if left <= 0:
            raise BudgetStop("execution_deadline")
        return left

    def finalization_left(self) -> float:
        return max(0.0, self.finalization_deadline - self.clock())

    def remaining_requests(self, attempts: Sequence[ModelAttempt]) -> int:
        return self.config.generation_requests - len(attempts)

    def available_model_tokens(self, attempts: Sequence[ModelAttempt]) -> int:
        if self.remaining_requests(attempts) <= 0:
            raise BudgetStop("model_request_limit")
        if any(attempt.usage is None for attempt in attempts):
            raise BudgetStop("model_usage_unknown")
        return self.config.total_tokens - sum(
            attempt.usage.input_tokens + attempt.usage.output_tokens
            for attempt in attempts if attempt.usage is not None
        )

    def can_start_action(self, attempts: Sequence[ModelAttempt]) -> bool:
        try:
            return (self.remaining_requests(attempts) > 1
                    and self.execution_left() > self.config.model_timeout_seconds
                    + self.config.tool_timeout_seconds
                    and self.available_model_tokens(attempts) >= 2 * (
                        self.config.input_tokens + self.config.output_tokens))
        except BudgetStop:
            return False

    def allow_model(self, attempts: Sequence[ModelAttempt], *, input_size: int,
                    reserve_final: bool = False) -> ModelAllowance:
        time = self.execution_left()
        available = self.available_model_tokens(attempts)
        if input_size > self.config.input_tokens:
            raise BudgetStop("context_limit")
        request_slots = self.remaining_requests(attempts)
        if reserve_final:
            if request_slots <= 1 or time <= (self.config.model_timeout_seconds
                                              + self.config.tool_timeout_seconds):
                raise BudgetStop("final_reserve")
            available -= self.config.input_tokens + self.config.output_tokens
            time -= self.config.model_timeout_seconds + self.config.tool_timeout_seconds
            request_slots -= 1
        tokens = min(self.config.output_tokens, available - input_size)
        if tokens <= 0:
            raise BudgetStop("final_reserve" if reserve_final else "model_token_limit")
        return ModelAllowance(tokens, min(time, self.config.model_timeout_seconds), request_slots)
