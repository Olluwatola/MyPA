"""Live Ollama tool-call smoke (N-12's local path). Skipped unless an Ollama server is
reachable at `settings.OLLAMA_BASE_URL`, so the suite stays green with or without it.

Run against a tool-capable local model (qwen2.5 by default; override with
`OLLAMA_SMOKE_MODEL`). This is the one check that the tool-calling wiring works end to end
against a real model, since the Anthropic tool path stays mock-only until a paid key (N-12).
"""

import os

import httpx
import pytest

from src.app.core.config import settings
from src.app.core.llm.provider import LlmMessage, LlmProviderCompletionRequest, ToolDefinition
from src.app.core.llm.providers.openai_compatible_provider import OpenAiCompatibleLlmProvider

SMOKE_MODEL = os.getenv("OLLAMA_SMOKE_MODEL", "qwen2.5:7b")


def _ollama_reachable() -> bool:
    root = settings.OLLAMA_BASE_URL.removesuffix("/v1")
    try:
        return httpx.get(root, timeout=2.0).status_code < 500
    except httpx.HTTPError:
        return False


pytestmark = pytest.mark.skipif(not _ollama_reachable(), reason="Ollama not reachable at OLLAMA_BASE_URL")


@pytest.mark.asyncio
async def test_live_ollama_returns_a_tool_call():
    provider = OpenAiCompatibleLlmProvider(
        base_url=settings.OLLAMA_BASE_URL,
        api_key=settings.OLLAMA_API_KEY.get_secret_value(),
        model=SMOKE_MODEL,
        provider_label="ollama",
    )
    request = LlmProviderCompletionRequest(
        messages=[LlmMessage(role="user", content="What is the weather in Paris?")],
        tools=[
            ToolDefinition(
                name="get_weather",
                description="Get the current weather for a city",
                parameters={
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            )
        ],
        tool_choice="any",
    )

    result = await provider.complete(request)

    assert result.stop_reason == "tool_use"
    assert result.tool_calls is not None
    assert result.tool_calls[0].name == "get_weather"
    assert "city" in result.tool_calls[0].arguments
