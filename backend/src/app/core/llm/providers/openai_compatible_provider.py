"""One adapter covers OpenAI itself, Azure OpenAI, OpenRouter, or a local runner
(Ollama/vLLM/LM Studio) — swapped purely via `base_url`/`api_key`/`model` at
construction. Structured output maps to the native `response_format: {type:
"json_schema", ...}` mechanism; tool calling maps to the native `tools` / `tool_calls`
mechanism (qwen2.5 on Ollama supports it)."""

import json
from decimal import Decimal
from typing import Any

import httpx

from ...exceptions.http_exceptions import UnprocessableEntityException
from ...utils.http_retry import execute_with_retry
from ..errors import raise_for_llm_status
from ..provider import LlmCompletionResult, LlmMessage, LlmProviderCompletionRequest, LlmUsage, ToolCall

_TOOL_CHOICE_MAP = {"auto": "auto", "any": "required", "none": "none"}


def _strict_schema(schema: Any) -> Any:
    """Copy of a JSON schema meeting OpenAI's strict structured-output rules, which OpenAI-family hosts
    (e.g. Azure behind OpenRouter) enforce: every object gets `additionalProperties: false` (unless it
    already sets it, e.g. a map) and lists every property in `required`. Pydantic optional fields are
    already `anyOf [..., null]`, so they stay optional in practice — the model just sends null.
    Returns a copy: the caller's schema is a shared module constant, possibly used by another tier."""
    if isinstance(schema, list):
        return [_strict_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    strict = {key: _strict_schema(value) for key, value in schema.items()}
    if strict.get("type") == "object" or "properties" in strict:
        strict.setdefault("additionalProperties", False)
        if "properties" in strict:
            strict["required"] = list(strict["properties"])
    return strict


class OpenAiCompatibleLlmProvider:
    def _reported_cost(self, usage: dict) -> Decimal | None:
        """OpenRouter puts the charge in `usage.cost` (1 credit = $1). Other providers don't."""
        cost = usage.get("cost") if self._provider_label == "openrouter" else None
        return None if cost is None else Decimal(str(cost))

    def __init__(self, base_url: str, api_key: str, model: str, provider_label: str = "openai_compatible"):
        self._base_url = base_url
        self._api_key = api_key
        self._model = model
        self._provider_label = provider_label

    async def complete(self, request: LlmProviderCompletionRequest) -> LlmCompletionResult:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [self._to_openai_message(m) for m in request.messages],
        }
        if request.max_tokens is not None:
            body["max_tokens"] = request.max_tokens
        if request.response_format:
            schema = request.response_format.schema_
            # shortcut: Gemini's endpoint is left as-is (it works today and its additionalProperties
            # support is unverified); drop this exception once Gemini is live-checked with it.
            if self._provider_label != "gemini":
                schema = _strict_schema(schema)
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": request.response_format.name, "schema": schema},
            }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in request.tools
            ]
            if request.tool_choice:
                body["tool_choice"] = _TOOL_CHOICE_MAP[request.tool_choice]

        # One client for the whole retry sequence — a fresh AsyncClient (and a fresh TCP/
        # TLS handshake) per attempt would defeat the point of retrying quickly.
        async with httpx.AsyncClient() as client:

            async def _post() -> httpx.Response:
                return await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}", "content-type": "application/json"},
                    json=body,
                    # Read timeout is a ceiling on one model call: high enough for a slow cloud
                    # "thinking" turn (observed ~166s on Gemini), low enough that a genuinely hung
                    # call surfaces in minutes, not 10. Connect stays short so a down server fails
                    # fast. shortcut: 240s suits the cloud tiers; bump it back toward 600s if you
                    # switch a tier to local CPU Ollama, whose cold-load call can run far longer.
                    timeout=httpx.Timeout(240.0, connect=15.0),
                )

            response = await execute_with_retry(_post)

        raise_for_llm_status(response, self._provider_label)
        data = response.json()

        choices = data.get("choices") or []
        if not choices:
            raise UnprocessableEntityException(
                f"{self._provider_label} response had no choices (e.g. a content-filtered response)"
            )

        message = choices[0]["message"]
        return LlmCompletionResult(
            text=message.get("content") or "",
            model=data.get("model", self._model),
            provider=self._provider_label,
            usage=LlmUsage(
                prompt_tokens=data["usage"]["prompt_tokens"],
                completion_tokens=data["usage"]["completion_tokens"],
                cost_usd=self._reported_cost(data["usage"]),
            ),
            tool_calls=self._extract_tool_calls(message),
            stop_reason="tool_use" if choices[0].get("finish_reason") == "tool_calls" else "end_turn",
        )

    @staticmethod
    def _to_openai_message(m: LlmMessage) -> dict[str, Any]:
        if m.role == "tool":
            return {"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content or ""}
        if m.role == "assistant" and m.tool_calls:
            return {
                "role": "assistant",
                "content": m.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                        **({"extra_content": tc.extra_content} if tc.extra_content else {}),
                    }
                    for tc in m.tool_calls
                ],
            }
        return {"role": m.role, "content": m.content or ""}

    @staticmethod
    def _extract_tool_calls(message: dict[str, Any]) -> list[ToolCall] | None:
        calls = [
            ToolCall(
                id=tc["id"],
                name=tc["function"]["name"],
                arguments=json.loads(tc["function"]["arguments"] or "{}"),
                extra_content=tc.get("extra_content"),
            )
            for tc in message.get("tool_calls") or []
        ]
        return calls or None
