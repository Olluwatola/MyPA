"""Unit tests for core/chat/jobs.py::run_chat_reply — the in-app reply ARQ job (Feature Fb):
a plain reply stores an in_app assistant row and publishes it; an `ask` interrupt publishes the
interrupt row generate_chat_reply already stored (no duplicate); a budget-exceeded turn falls back to
the fixed limit reply."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from uuid6 import uuid7

from src.app.core.chat import jobs
from src.app.core.llm.conversation import ConversationReply
from src.app.core.llm.service import BudgetExceededError

MODULE = "src.app.core.chat.jobs"

_SENTINEL = object()


class _CM:
    async def __aenter__(self):
        return AsyncMock()

    async def __aexit__(self, *exc):
        return False


def _env(reply, *, interrupt_row=None, created_row=None, user=_SENTINEL):
    created = created_row or {"seq": 10, "id": uuid7(), "content": "reply"}
    user_val = {"id": uuid7(), "timezone": "UTC"} if user is _SENTINEL else user
    ns = SimpleNamespace(
        crud_users=AsyncMock(get=AsyncMock(return_value=user_val)),
        crud_messages=AsyncMock(
            create=AsyncMock(return_value=created),
            get_multi=AsyncMock(return_value={"data": [interrupt_row] if interrupt_row else []}),
        ),
        generate=AsyncMock(return_value=reply),
        publish=AsyncMock(),
        created=created,
    )
    cm = patch.multiple(
        MODULE,
        local_session=lambda: _CM(),
        cache=AsyncMock(),  # cache.client is truthy → publish path taken
        crud_users=ns.crud_users,
        crud_messages=ns.crud_messages,
        generate_chat_reply=ns.generate,
        publish_message=ns.publish,
        answer_typed=AsyncMock(return_value=False),
    )
    return cm, ns


class TestRunChatReply:
    @pytest.mark.asyncio
    async def test_plain_reply_stores_in_app_assistant_row_and_publishes(self):
        row = {"seq": 10, "id": uuid7(), "content": "Here you go."}
        cm, ns = _env(ConversationReply(text="Here you go."), created_row=row)
        with cm:
            await jobs.run_chat_reply({"redis": AsyncMock()}, str(uuid4()), str(uuid4()))
        stored = ns.crud_messages.create.call_args.kwargs["object"]
        assert stored.role == "assistant" and stored.channel == "in_app" and stored.type == "text"
        assert stored.content == "Here you go."
        ns.publish.assert_awaited_once()
        assert ns.publish.call_args.args[2] is row  # the stored row is what's published

    @pytest.mark.asyncio
    async def test_interrupt_publishes_the_stored_interrupt_not_a_duplicate(self):
        interrupt = {"seq": 11, "id": uuid7(), "type": "interrupt", "content": "Which one?"}
        cm, ns = _env(ConversationReply(text="Which one?", interrupt=True), interrupt_row=interrupt)
        with cm:
            await jobs.run_chat_reply({"redis": AsyncMock()}, str(uuid4()), str(uuid4()))
        ns.crud_messages.create.assert_not_awaited()  # generate_chat_reply already stored it
        ns.publish.assert_awaited_once()
        assert ns.publish.call_args.args[2] is interrupt

    @pytest.mark.asyncio
    async def test_budget_exceeded_falls_back_to_the_fixed_limit_reply(self):
        cm, ns = _env(None)
        ns.generate.side_effect = BudgetExceededError()
        with cm:
            await jobs.run_chat_reply({"redis": AsyncMock()}, str(uuid4()), str(uuid4()))
        assert ns.crud_messages.create.call_args.kwargs["object"].content == jobs.DAILY_LIMIT_REPLY

    @pytest.mark.asyncio
    async def test_any_failure_sends_and_publishes_the_fixed_failure_reply(self):
        # e.g. the provider's 429 — the open chat must get a reply instead of thinking dots forever.
        cm, ns = _env(None)
        ns.generate.side_effect = RuntimeError("openrouter API error: 429")
        with cm:
            await jobs.run_chat_reply({"redis": AsyncMock()}, str(uuid4()), str(uuid4()))
        stored = ns.crud_messages.create.call_args.kwargs["object"]
        assert stored.content == jobs.FAILED_REPLY and stored.role == "assistant"
        ns.publish.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unknown_user_drops(self):
        cm, ns = _env(ConversationReply(text="x"), user=None)
        with cm:
            await jobs.run_chat_reply({"redis": AsyncMock()}, str(uuid4()), str(uuid4()))
        ns.generate.assert_not_awaited()
        ns.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_slow_model_sends_the_too_long_reply_and_logs_it():
    cm, ns = _env(None)
    ns.generate.side_effect = httpx.ReadTimeout("slow")
    with cm, patch(f"{MODULE}.log_timeout", AsyncMock()) as log:
        await jobs.run_chat_reply({"redis": AsyncMock()}, str(uuid4()), str(uuid4()))
    assert ns.crud_messages.create.call_args.kwargs["object"].content == jobs.TIMEOUT_REPLY
    ns.publish.assert_awaited_once()
    log.assert_awaited_once()
