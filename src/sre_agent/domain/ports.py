from collections.abc import Sequence
from typing import Literal, Protocol

from pydantic import JsonValue, NonNegativeInt

from .models import Candidate, Contract, RunContext, Text, ToolResult


class TokenUsage(Contract):
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt


class ToolAction(Contract):
    name: Text
    arguments: dict[str, JsonValue]


class GenerationResponse(Contract):
    output: ToolAction | Candidate
    usage: TokenUsage | None = None
    usage_source: Literal["reported", "simulated", "unknown"] = "unknown"
    response_id: Text | None = None


class GenerationPort(Protocol):
    def generate(
        self,
        messages: Sequence[dict[str, JsonValue]],
        tool_schemas: Sequence[dict[str, JsonValue]],
        remaining_tokens: int,
    ) -> GenerationResponse: ...


class ToolPort(Protocol):
    def execute(self, context: RunContext, arguments: Contract) -> ToolResult: ...


class EmbeddingPort(Protocol):
    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...
