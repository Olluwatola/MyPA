"""Live Ollama tool-call smoke (N-12's local path). Skipped unless an Ollama server is
reachable at `settings.OLLAMA_BASE_URL`, so the suite stays green with or without it.

Run against a tool-capable local model (qwen2.5 by default; override with
`OLLAMA_SMOKE_MODEL`). This is the one check that the tool-calling wiring works end to end
against a real model, since the Anthropic tool path stays mock-only until a paid key (N-12).
"""

import os
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest

from src.app.core.config import settings
from src.app.core.llm.agent import AgentResult, AgentSuspended, Tool, resume_agent, run_agent
from src.app.core.llm.provider import LlmMessage, LlmProviderCompletionRequest, ToolDefinition
from src.app.core.llm.providers.openai_compatible_provider import OpenAiCompatibleLlmProvider
from src.app.core.llm.service import LlmService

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


def _ollama_service() -> LlmService:
    provider = OpenAiCompatibleLlmProvider(
        base_url=settings.OLLAMA_BASE_URL,
        api_key=settings.OLLAMA_API_KEY.get_secret_value(),
        model=SMOKE_MODEL,
        provider_label="ollama",
    )
    return LlmService({"low": provider, "medium": provider, "high": provider})


@pytest.mark.asyncio
async def test_live_ollama_agent_react_loop():
    """The full harness against a real model: the agent calls a read tool, the loop runs
    the handler, the observation is fed back, and the model answers using it."""
    handler = AsyncMock(return_value="The user has 2 open tasks: Buy milk and Call Sam.")
    tool = Tool(
        definition=ToolDefinition(
            name="search_tasks",
            description="List the user's tasks.",
            parameters={"type": "object", "properties": {}},
        ),
        handler=handler,
    )
    messages = [
        LlmMessage(role="system", content="You are a helpful assistant. Use your tools to answer about the user."),
        LlmMessage(role="user", content="How many open tasks do I have? Use your tools, then tell me the number."),
    ]

    with patch("src.app.core.llm.agent.service.llm_service", _ollama_service()):
        result = await run_agent(db=None, user_id=None, messages=messages, tools=[tool])  # type: ignore[arg-type]

    handler.assert_awaited()
    assert any(name == "search_tasks" for name, _ in result.tool_calls)
    assert "2" in result.text


@pytest.mark.asyncio
async def test_live_ollama_agent_write_suspends_then_resumes():
    """The full confirm guardrail against a real model: a write tool suspends the run for
    confirmation (its handler must NOT have run yet), and `resume_agent` executes it on 'run'."""
    handler = AsyncMock(return_value="Task 'Buy milk' created.")
    tool = Tool(
        definition=ToolDefinition(
            name="create_task",
            description="Create a new task for the user.",
            parameters={"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]},
        ),
        handler=handler,
        writes=True,
        confirm_label=lambda a: f"Create task '{a.get('title')}'?",
    )
    messages = [
        LlmMessage(role="system", content="You are a helpful assistant. Use your tools to do what the user asks."),
        LlmMessage(role="user", content="Please add a task to buy milk."),
    ]

    with patch("src.app.core.llm.agent.service.llm_service", _ollama_service()):
        suspended = await run_agent(db=None, user_id=None, messages=messages, tools=[tool])  # type: ignore[arg-type]
        assert isinstance(suspended, AgentSuspended)
        assert suspended.tool_name == "create_task"
        handler.assert_not_awaited()  # suspended BEFORE running the write
        result = await resume_agent(db=None, user_id=None, state=suspended.state, decision="run", tools=[tool])  # type: ignore[arg-type]

    handler.assert_awaited_once()
    assert isinstance(result, AgentResult)


@pytest.mark.asyncio
async def test_live_ollama_intake_router_classifies():
    """The structured intake classifier against a real model: a tool-worthy question routes to
    the agent, a greeting routes to the one-shot reply."""
    from src.app.core.llm.chat import classify_intake

    with patch("src.app.core.llm.chat.service.llm_service", _ollama_service()):
        agenty = await classify_intake("What are my open tasks and when are they due?", uuid4())
        simple = await classify_intake("hey, how's it going?", uuid4())

    assert agenty in ("agent", "plan")  # needs the user's data; 3-way router may call it either
    assert simple == "simple"


@pytest.mark.asyncio
async def test_live_ollama_plan_steps_breaks_down_a_request():
    """Plan-and-execute against a real model: a multi-step request yields a concrete step list."""
    from src.app.core.llm.chat import LlmMessage as ChatLlmMessage
    from src.app.core.llm.chat import plan_steps

    with patch("src.app.core.llm.chat.service.llm_service", _ollama_service()):
        steps = await plan_steps(
            [ChatLlmMessage(role="user", content="Create a task to email Sam, then mark my 'draft report' task done.")],
            uuid4(),
        )

    assert len(steps) >= 1 and all(isinstance(s, str) and s for s in steps)
