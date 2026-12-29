"""Same shape as test_anthropic_provider.py, asserting response_format maps to the
native `json_schema` response-format mechanism instead of a forced tool call."""

from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import HTTPException

from src.app.core.exceptions.http_exceptions import UnauthorizedException, UnprocessableEntityException
from src.app.core.llm.provider import (
    LlmMessage,
    LlmProviderCompletionRequest,
    LlmProviderResponseFormat,
    ToolCall,
    ToolDefinition,
)
from src.app.core.llm.providers.openai_compatible_provider import OpenAiCompatibleLlmProvider

SUCCESS_BODY = {
    "model": "gpt-5-mini",
    "choices": [{"message": {"content": "hello"}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
}

TOOL_CALL_BODY = {
    "model": "qwen2.5",
    "choices": [
        {
            "finish_reason": "tool_calls",
            "message": {
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "search_tasks", "arguments": '{"query": "groceries"}'},
                    }
                ],
            },
        }
    ],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
}


def make_response(status_code: int, json_body: dict) -> httpx.Response:
    return httpx.Response(status_code=status_code, json=json_body)


def make_fake_async_client_class(mock_post: AsyncMock) -> type:
    """A minimal async-context-manager stand-in for httpx.AsyncClient that counts how
    many times it was *constructed* — patching `.post` alone can't tell a single reused
    client from a fresh one per retry attempt, since `.post` is a class attribute either
    way."""

    class FakeAsyncClient:
        instances_created = 0

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            FakeAsyncClient.instances_created += 1
            self.post = mock_post

        async def __aenter__(self) -> "FakeAsyncClient":
            return self

        async def __aexit__(self, *exc_info: Any) -> None:
            return None

    return FakeAsyncClient


class TestOpenAiCompatibleLlmProviderRequestShape:
    @pytest.mark.asyncio
    async def test_plain_text_request_shape(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="https://api.openai.com/v1", api_key="test-key", model="gpt-5-mini", provider_label="openai"
        )
        request = LlmProviderCompletionRequest(messages=[LlmMessage(role="user", content="Hi")])

        mock_post = AsyncMock(return_value=make_response(200, SUCCESS_BODY))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            result = await provider.complete(request)

        assert result.text == "hello"
        assert result.provider == "openai"
        assert result.usage.prompt_tokens == 10
        assert result.usage.completion_tokens == 5

        call_args = mock_post.call_args
        assert call_args.args[0] == "https://api.openai.com/v1/chat/completions"
        assert call_args.kwargs["headers"]["Authorization"] == "Bearer test-key"
        body = call_args.kwargs["json"]
        assert body["messages"] == [{"role": "user", "content": "Hi"}]
        assert "response_format" not in body

    @pytest.mark.asyncio
    async def test_response_format_maps_to_native_json_schema(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="http://localhost:11434/v1", api_key="ollama", model="llama3.1:8b", provider_label="ollama"
        )
        response_format = LlmProviderResponseFormat(name="record_memory_extraction", schema_={"type": "object"})
        request = LlmProviderCompletionRequest(
            messages=[LlmMessage(role="user", content="Extract this")], response_format=response_format
        )

        mock_post = AsyncMock(return_value=make_response(200, SUCCESS_BODY))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            result = await provider.complete(request)

        assert result.provider == "ollama"
        body = mock_post.call_args.kwargs["json"]
        assert body["response_format"] == {
            "type": "json_schema",
            "json_schema": {
                "name": "record_memory_extraction",
                "schema": {"type": "object", "additionalProperties": False},
            },
        }

    @pytest.mark.asyncio
    async def test_response_format_made_strict_without_mutating_the_schema(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="https://openrouter.ai/api/v1", api_key="k", model="openai/gpt-5-nano", provider_label="openrouter"
        )
        schema = {
            "type": "object",
            "properties": {
                "reply": {"type": "string"},
                "pick": {"anyOf": [{"$ref": "#/$defs/Pick"}, {"type": "null"}]},
            },
            "$defs": {
                "Pick": {"type": "object", "properties": {"id": {"type": "string"}}},
                "Tags": {"type": "object", "additionalProperties": {"type": "string"}},  # a map: left as-is
            },
        }
        request = LlmProviderCompletionRequest(
            messages=[LlmMessage(role="user", content="Hi")],
            response_format=LlmProviderResponseFormat(name="reply_to_user", schema_=schema),
        )

        mock_post = AsyncMock(return_value=make_response(200, SUCCESS_BODY))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            await provider.complete(request)

        sent = mock_post.call_args.kwargs["json"]["response_format"]["json_schema"]["schema"]
        assert sent["additionalProperties"] is False
        assert sent["required"] == ["reply", "pick"]  # every property, optional ones included
        assert sent["$defs"]["Pick"]["required"] == ["id"]
        assert sent["$defs"]["Pick"]["additionalProperties"] is False
        assert sent["$defs"]["Tags"]["additionalProperties"] == {"type": "string"}
        assert "additionalProperties" not in schema and "required" not in schema  # shared constant untouched

    @pytest.mark.asyncio
    async def test_gemini_response_format_schema_sent_unchanged(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            api_key="k",
            model="gemini-3.5-flash",
            provider_label="gemini",
        )
        request = LlmProviderCompletionRequest(
            messages=[LlmMessage(role="user", content="Hi")],
            response_format=LlmProviderResponseFormat(name="x", schema_={"type": "object"}),
        )

        mock_post = AsyncMock(return_value=make_response(200, SUCCESS_BODY))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            await provider.complete(request)

        assert mock_post.call_args.kwargs["json"]["response_format"]["json_schema"]["schema"] == {"type": "object"}

    @pytest.mark.asyncio
    async def test_tool_definitions_serialized_and_choice_mapped(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="http://localhost:11434/v1", api_key="ollama", model="qwen2.5", provider_label="ollama"
        )
        request = LlmProviderCompletionRequest(
            messages=[LlmMessage(role="user", content="Find my grocery task")],
            tools=[
                ToolDefinition(
                    name="search_tasks",
                    description="Search the user's tasks",
                    parameters={"type": "object", "properties": {"query": {"type": "string"}}},
                )
            ],
            tool_choice="auto",
        )

        mock_post = AsyncMock(return_value=make_response(200, TOOL_CALL_BODY))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            await provider.complete(request)

        body = mock_post.call_args.kwargs["json"]
        assert body["tools"] == [
            {
                "type": "function",
                "function": {
                    "name": "search_tasks",
                    "description": "Search the user's tasks",
                    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
                },
            }
        ]
        assert body["tool_choice"] == "auto"

    @pytest.mark.asyncio
    async def test_tool_call_response_parsed(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="http://localhost:11434/v1", api_key="ollama", model="qwen2.5", provider_label="ollama"
        )
        request = LlmProviderCompletionRequest(
            messages=[LlmMessage(role="user", content="Find my grocery task")],
            tools=[ToolDefinition(name="search_tasks", description="", parameters={"type": "object"})],
        )

        mock_post = AsyncMock(return_value=make_response(200, TOOL_CALL_BODY))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            result = await provider.complete(request)

        assert result.text == ""
        assert result.stop_reason == "tool_use"
        assert result.tool_calls == [ToolCall(id="call_1", name="search_tasks", arguments={"query": "groceries"})]

    @pytest.mark.asyncio
    async def test_tool_result_round_trip_message_shape(self):
        """An assistant tool-call turn serializes `arguments` back to a JSON string under
        `function`, and a tool-result turn becomes a `role: tool` message with its id."""
        provider = OpenAiCompatibleLlmProvider(
            base_url="http://localhost:11434/v1", api_key="ollama", model="qwen2.5", provider_label="ollama"
        )
        request = LlmProviderCompletionRequest(
            messages=[
                LlmMessage(role="user", content="Find my grocery task"),
                LlmMessage(
                    role="assistant",
                    content=None,
                    tool_calls=[ToolCall(id="call_1", name="search_tasks", arguments={"query": "groceries"})],
                ),
                LlmMessage(role="tool", tool_call_id="call_1", content="Found: Buy groceries"),
            ],
        )

        mock_post = AsyncMock(return_value=make_response(200, SUCCESS_BODY))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            await provider.complete(request)

        messages = mock_post.call_args.kwargs["json"]["messages"]
        assert messages[1] == {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "search_tasks", "arguments": '{"query": "groceries"}'},
                }
            ],
        }
        assert messages[2] == {"role": "tool", "tool_call_id": "call_1", "content": "Found: Buy groceries"}

    @pytest.mark.asyncio
    async def test_plain_text_response_has_no_tool_calls(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="https://api.openai.com/v1", api_key="test-key", model="gpt-5-mini", provider_label="openai"
        )
        request = LlmProviderCompletionRequest(messages=[LlmMessage(role="user", content="Hi")])

        mock_post = AsyncMock(return_value=make_response(200, SUCCESS_BODY))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            result = await provider.complete(request)

        assert result.tool_calls is None
        assert result.stop_reason == "end_turn"
        assert "tools" not in mock_post.call_args.kwargs["json"]

    @pytest.mark.asyncio
    async def test_500_maps_to_bad_gateway(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="https://api.openai.com/v1", api_key="test-key", model="gpt-5-mini", provider_label="openai"
        )
        request = LlmProviderCompletionRequest(messages=[LlmMessage(role="user", content="Hi")])

        mock_post = AsyncMock(return_value=make_response(500, {"error": "boom"}))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            with pytest.raises(HTTPException) as exc_info:
                await provider.complete(request)

        assert exc_info.value.status_code == 502

    @pytest.mark.asyncio
    async def test_402_out_of_credits_maps_to_bad_gateway(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="https://openrouter.ai/api/v1", api_key="k", model="openai/gpt-5-mini", provider_label="openrouter"
        )
        request = LlmProviderCompletionRequest(messages=[LlmMessage(role="user", content="Hi")])

        mock_post = AsyncMock(return_value=make_response(402, {"error": {"message": "Insufficient credits"}}))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            with pytest.raises(HTTPException) as exc_info:
                await provider.complete(request)

        assert exc_info.value.status_code == 502
        mock_post.assert_awaited_once()  # not retried

    @pytest.mark.asyncio
    async def test_401_maps_to_unauthorized(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="https://api.openai.com/v1", api_key="bad-key", model="gpt-5-mini", provider_label="openai"
        )
        request = LlmProviderCompletionRequest(messages=[LlmMessage(role="user", content="Hi")])

        mock_post = AsyncMock(return_value=make_response(401, {"error": "invalid api key"}))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            with pytest.raises(UnauthorizedException):
                await provider.complete(request)

    @pytest.mark.asyncio
    async def test_empty_choices_raises_controlled_exception(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="https://api.openai.com/v1", api_key="test-key", model="gpt-5-mini", provider_label="openai"
        )
        request = LlmProviderCompletionRequest(messages=[LlmMessage(role="user", content="Hi")])

        content_filtered_body = {
            "model": "gpt-5-mini",
            "choices": [],
            "usage": {"prompt_tokens": 1, "completion_tokens": 0},
        }
        mock_post = AsyncMock(return_value=make_response(200, content_filtered_body))
        with patch.object(httpx.AsyncClient, "post", mock_post):
            with pytest.raises(UnprocessableEntityException):
                await provider.complete(request)

    @pytest.mark.asyncio
    async def test_one_client_is_reused_across_retries(self):
        provider = OpenAiCompatibleLlmProvider(
            base_url="https://api.openai.com/v1", api_key="test-key", model="gpt-5-mini", provider_label="openai"
        )
        request = LlmProviderCompletionRequest(messages=[LlmMessage(role="user", content="Hi")])

        responses = [make_response(429, {}), make_response(200, SUCCESS_BODY)]
        mock_post = AsyncMock(side_effect=responses)
        fake_client_class = make_fake_async_client_class(mock_post)
        with (
            patch("httpx.AsyncClient", fake_client_class),
            patch("src.app.core.utils.http_retry.anyio.sleep", AsyncMock()),
        ):
            await provider.complete(request)

        assert mock_post.call_count == 2
        assert fake_client_class.instances_created == 1


class TestReportedCost:
    @pytest.mark.parametrize(
        ("label", "usage", "expected"),
        [
            ("openrouter", {"cost": 0.0000123}, Decimal("0.0000123")),
            ("openrouter", {"cost": 0}, Decimal(0)),
            ("openrouter", {}, None),
            ("openai", {"cost": 5}, None),
        ],
    )
    @pytest.mark.asyncio
    async def test_cost_is_taken_from_openrouter_only(self, label, usage, expected):
        body = {**SUCCESS_BODY, "usage": {**SUCCESS_BODY["usage"], **usage}}
        post = AsyncMock(return_value=make_response(200, body))
        provider = OpenAiCompatibleLlmProvider(base_url="https://x.test/v1", api_key="k", model="m", provider_label=label)
        with patch.object(httpx, "AsyncClient", make_fake_async_client_class(post)):
            result = await provider.complete(LlmProviderCompletionRequest(messages=[LlmMessage(role="user", content="Hi")]))
        assert result.usage.cost_usd == expected
        assert (result.usage.prompt_tokens, result.usage.completion_tokens) == (10, 5)
