from collections import deque
from collections.abc import Iterable, Sequence

from sre_agent.domain.ports import GenerationResponse

from .model import Message, ModelBudgetExhausted, ModelError, ModelProtocolError


class ScriptedModel:
    def __init__(self, responses: Iterable[GenerationResponse | ModelError]):
        self._responses = deque(responses)

    @property
    def remaining(self) -> int:
        return len(self._responses)

    def generate(
        self, messages: Sequence[Message], tool_schemas: Sequence[Message], remaining_tokens: int,
    ) -> GenerationResponse:
        if remaining_tokens <= 0:
            raise ModelBudgetExhausted("model token budget exhausted")
        if not self._responses:
            raise ModelProtocolError("scripted model responses exhausted")
        response = self._responses.popleft()
        if isinstance(response, ModelError):
            raise response
        return response.model_copy(deep=True, update={
            "usage_source": "simulated" if response.usage is not None else "unknown",
            "response_id": None,
        })
