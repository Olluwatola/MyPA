"""A chat reply gives up on a hanging model call and still answers the user (issue 28)."""

import asyncio
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest

from src.app.core.llm import deadline
from src.app.core.llm.provider import LlmMessage, LlmProviderCompletionRequest
from src.app.core.llm.providers.anthropic_provider import AnthropicLlmProvider
from src.app.core.llm.providers.openai_compatible_provider import OpenAiCompatibleLlmProvider


@pytest.mark.parametrize(
    "provider",
    [
        AnthropicLlmProvider(api_key="test", model="m"),
        OpenAiCompatibleLlmProvider(api_key="test", model="m", base_url="http://model.test/v1", provider_label="T"),
    ],
)
@pytest.mark.asyncio
async def test_a_hanging_call_is_tried_four_times_then_times_out(provider):
    calls = 0

    async def hang(*args, **kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(30)

    request = LlmProviderCompletionRequest(messages=[LlmMessage(role="user", content="hi")], timeout_seconds=0.01)
    with patch.object(httpx.AsyncClient, "post", hang), pytest.raises(httpx.ReadTimeout):
        await provider.complete(request)
    assert calls == 4


@pytest.mark.asyncio
async def test_only_chat_work_gets_the_short_limit_and_the_whole_reply_is_capped():
    assert deadline.call_timeout_seconds() == 240
    async with deadline.chat_deadline():
        assert deadline.call_timeout_seconds() == 60
    assert deadline.call_timeout_seconds() == 240

    with patch.object(deadline.settings, "CHAT_REPLY_DEADLINE_SECONDS", 0.01), pytest.raises(TimeoutError):
        async with deadline.chat_deadline():
            await asyncio.sleep(30)


@pytest.mark.asyncio
async def test_the_log_row_holds_ids_only(mock_db):
    user_id, conversation_id = uuid4(), uuid4()
    with (
        patch.object(deadline, "conversation_exists", AsyncMock(return_value=True)),
        patch.object(deadline.crud_ai_decision_logs, "create", AsyncMock()) as create,
    ):
        await deadline.log_timeout(mock_db, user_id, conversation_id)
    row = create.await_args.kwargs["object"]
    assert (row.user_id, row.conversation_id) == (user_id, conversation_id)
    assert row.tools == [{"engine": "model_call", "ok": False, "error": "timeout"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("job", ["resume_agent_run", "resume_agent_ask", "process_telegram_message"])
async def test_the_jobs_allow_longer_than_the_reply_deadline(job):
    from src.app.core.config import settings
    from src.app.core.worker import WorkerSettings

    registered = next(f for f in WorkerSettings.functions if getattr(f, "name", "") == job)
    assert registered.timeout_s > settings.CHAT_REPLY_DEADLINE_SECONDS
