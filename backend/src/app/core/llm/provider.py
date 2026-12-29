"""The shared interface every LLM provider adapter implements.

`Protocol` (structural typing), not an ABC — matches this project's general preference
for lightweight interfaces over inheritance; both adapters in `providers/` satisfy this
without subclassing anything here.
"""

from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel

LlmTier = Literal["high", "medium", "low"]
LlmRole = Literal["system", "user", "assistant", "tool"]
LlmToolChoice = Literal["auto", "any", "none"]
LlmStopReason = Literal["end_turn", "tool_use"]


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict
    # Opaque provider passthrough echoed back verbatim on the replayed assistant turn. Gemini 3's
    # OpenAI-compat endpoint returns a thought_signature here and 400s if it isn't sent back; other
    # providers omit it, so carrying it is a no-op for them.
    extra_content: dict | None = None


class ToolDefinition(BaseModel):
    name: str
    description: str
    parameters: dict  # the output of a Pydantic model's `model_json_schema()`


class LlmMessage(BaseModel):
    role: LlmRole
    content: str | None = None
    # Set on an assistant turn that calls tools; `tool_call_id` set on a `tool`-role result turn.
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None


class LlmUsage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal | None = None  # what the provider says it charged, where it says


class LlmProviderResponseFormat(BaseModel):
    name: str
    schema_: dict  # the output of a Pydantic model's `model_json_schema()`


class LlmProviderCompletionRequest(BaseModel):
    messages: list[LlmMessage]
    timeout_seconds: float = 240  # one attempt, start to finish
    max_tokens: int | None = None
    response_format: LlmProviderResponseFormat | None = None
    tools: list[ToolDefinition] | None = None
    tool_choice: LlmToolChoice | None = None


class LlmCompletionResult(BaseModel):
    text: str
    model: str
    provider: str
    usage: LlmUsage
    tool_calls: list[ToolCall] | None = None
    stop_reason: LlmStopReason = "end_turn"


class LlmProvider(Protocol):
    async def complete(self, request: LlmProviderCompletionRequest) -> LlmCompletionResult: ...
