"""Anthropic adapter — hand-rolled `httpx` calls, no `anthropic` SDK dependency.

Structured output is achieved via a forced single tool-call: when `response_format` is
set, a single tool matching its `name`/`schema_` is declared and `tool_choice` forces the
model to call exactly that tool, so the tool's `input` is the structured payload. The
agent's tool-use path (free tool calls via `request.tools`) is separate from that forced
single-tool structured-output path and the two are never combined.
"""

import asyncio
import json
from typing import Any

import httpx

from ...exceptions.http_exceptions import UnprocessableEntityException
from ...utils.http_retry import execute_with_retry
from ..errors import raise_for_llm_status
from ..provider import (
    LlmCompletionResult,
    LlmMessage,
    LlmProviderCompletionRequest,
    LlmProviderResponseFormat,
    LlmStopReason,
    LlmUsage,
    ToolCall,
)

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_API_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 4096

_TOOL_CHOICE_MAP = {"auto": {"type": "auto"}, "any": {"type": "any"}, "none": {"type": "none"}}


class AnthropicLlmProvider:
    def __init__(self, api_key: str, model: str):
        self._api_key = api_key
        self._model = model

    async def complete(self, request: LlmProviderCompletionRequest) -> LlmCompletionResult:
        system, messages = self._split_system_messages(request.messages)
        body: dict[str, Any] = {
            "model": self._model,
            "max_tokens": request.max_tokens or DEFAULT_MAX_TOKENS,
            "messages": messages,
        }
        if system:
            body["system"] = system
        if request.response_format:
            body["tools"] = [
                {
                    "name": request.response_format.name,
                    "input_schema": request.response_format.schema_,
                }
            ]
            body["tool_choice"] = {"type": "tool", "name": request.response_format.name}
        elif request.tools:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in request.tools
            ]
            if request.tool_choice:
                body["tool_choice"] = _TOOL_CHOICE_MAP[request.tool_choice]

        # One client for the whole retry sequence — a fresh AsyncClient (and a fresh TCP/
        # TLS handshake) per attempt would defeat the point of retrying quickly.
        async with httpx.AsyncClient() as client:

            async def _post() -> httpx.Response:
                # httpx limits each chunk, not the whole answer, so the attempt is timed too.
                try:
                    async with asyncio.timeout(request.timeout_seconds):
                        return await client.post(
                            ANTHROPIC_API_URL,
                            headers={
                                "x-api-key": self._api_key,
                                "anthropic-version": ANTHROPIC_API_VERSION,
                                "content-type": "application/json",
                            },
                            json=body,
                            timeout=httpx.Timeout(request.timeout_seconds, connect=15.0),
                        )
                except TimeoutError as exc:
                    raise httpx.ReadTimeout("The model call took too long.") from exc

            response = await execute_with_retry(_post)

        raise_for_llm_status(response, "Anthropic")
        data = response.json()

        text = self._extract_text(data, request.response_format)
        tool_calls = None if request.response_format else self._extract_tool_calls(data)
        stop_reason: LlmStopReason = "tool_use" if data.get("stop_reason") == "tool_use" else "end_turn"
        return LlmCompletionResult(
            text=text,
            model=data.get("model", self._model),
            provider="anthropic",
            usage=LlmUsage(
                prompt_tokens=data["usage"]["input_tokens"],
                completion_tokens=data["usage"]["output_tokens"],
            ),
            tool_calls=tool_calls,
            stop_reason=stop_reason,
        )

    @classmethod
    def _split_system_messages(cls, messages: list[LlmMessage]) -> tuple[str | None, list[dict[str, Any]]]:
        """Anthropic doesn't accept a `system`-role message inside `messages` — it's a
        separate top-level field. Everything else is converted to Anthropic's content-block
        shape, which is where assistant tool-calls and tool results diverge from plain text."""
        system_parts = [m.content or "" for m in messages if m.role == "system"]
        remaining = [cls._to_anthropic_message(m) for m in messages if m.role != "system"]
        system = "\n\n".join(system_parts) if system_parts else None
        return system, remaining

    @staticmethod
    def _to_anthropic_message(m: LlmMessage) -> dict[str, Any]:
        if m.role == "tool":
            # A tool result rides back as a `user` message carrying a `tool_result` block.
            return {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content or ""}],
            }
        if m.role == "assistant" and m.tool_calls:
            blocks: list[dict[str, Any]] = []
            if m.content:
                blocks.append({"type": "text", "text": m.content})
            for tc in m.tool_calls:
                blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
            return {"role": "assistant", "content": blocks}
        return {"role": m.role, "content": m.content or ""}

    @staticmethod
    def _extract_text(data: dict[str, Any], response_format: LlmProviderResponseFormat | None) -> str:
        """Returns the assistant's plain text normally, or — when `response_format` was
        set — finds the `tool_use` content block and JSON-stringifies its `input` back
        into `.text`, so callers get a uniform "JSON text to parse" contract regardless
        of which adapter answered."""
        content_blocks: list[dict[str, Any]] = data.get("content", [])
        if response_format:
            for block in content_blocks:
                if block.get("type") == "tool_use":
                    return json.dumps(block.get("input", {}))
            raise UnprocessableEntityException("Anthropic response did not contain the expected tool_use block")

        for block in content_blocks:
            if block.get("type") == "text":
                return str(block.get("text", ""))
        return ""

    @staticmethod
    def _extract_tool_calls(data: dict[str, Any]) -> list[ToolCall] | None:
        calls = [
            ToolCall(id=block["id"], name=block["name"], arguments=block.get("input") or {})
            for block in data.get("content", [])
            if block.get("type") == "tool_use"
        ]
        return calls or None
