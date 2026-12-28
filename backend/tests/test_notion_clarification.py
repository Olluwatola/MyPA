"""Unit tests for the Notion clarification escalation (core/notion/clarification.py) after fold
#6: an insufficient-context block opens a dedicated `clarification` conversation and asks there,
instead of a one-shot question with goal quick-pick buttons. The old one-shot resolver and the
`notion_goal:` callback are gone."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.notion.clarification import escalate_insufficient_context, post_due_clarifications

MODULE = "src.app.core.notion.clarification"


def _env(*, row, link=None, asked_today=0, queued=()):
    sync_id = uuid7()
    execute = MagicMock()
    execute.all.return_value = [(sync_id, summary) for summary in queued]
    return (
        sync_id,
        execute,
        {
            "crud_notion_block_sync": MagicMock(get=AsyncMock(return_value=row), update=AsyncMock()),
            "crud_telegram_link": MagicMock(get=AsyncMock(return_value=link)),
            "crud_conversations": MagicMock(
                count=AsyncMock(return_value=asked_today), create=AsyncMock(return_value={"id": uuid7(), "created_at": datetime.now(UTC)})
            ),
            "crud_messages": MagicMock(create=AsyncMock(return_value={"id": uuid7()})),
            "crud_users": MagicMock(get=AsyncMock(return_value={"timezone": "UTC"})),
            "on_conversation_selected": AsyncMock(),
            "cache": MagicMock(client=None),
        },
    )


class TestEscalateInsufficientContext:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("field", ["clarification_requested_at", "clarification_summary"])
    async def test_a_block_already_asked_or_queued_is_not_asked_again(self, mock_db, field):
        sync_id, _, mocks = _env(row={field: "x"})
        with patch.multiple(MODULE, **mocks):
            await escalate_insufficient_context(mock_db, AsyncMock(), uuid7(), sync_id, "summary")

        mocks["crud_notion_block_sync"].update.assert_not_awaited()
        mocks["crud_conversations"].create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_without_telegram_the_question_is_posted_in_the_web_app(self, mock_db):
        sync_id, execute, mocks = _env(row={"id": 1}, queued=["ship the redesign"])
        mock_db.execute = AsyncMock(return_value=execute)
        redis = AsyncMock()
        with patch.multiple(MODULE, **mocks):
            await escalate_insufficient_context(mock_db, redis, uuid7(), sync_id, "ship the redesign")

        message = mocks["crud_messages"].create.call_args.kwargs["object"]
        assert message.channel == "in_app" and "ship the redesign" in message.content
        asked = mocks["crud_notion_block_sync"].update.await_args.kwargs["object"]
        assert asked["clarification_summary"] is None and asked["clarification_requested_at"]
        redis.enqueue_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_with_telegram_it_is_sent_there_too(self, mock_db):
        link = {"id": uuid7(), "telegram_chat_id": 42}
        _, execute, mocks = _env(row={}, link=link, queued=["ship it"])
        mock_db.execute = AsyncMock(return_value=execute)
        redis = AsyncMock()
        with patch.multiple(MODULE, **mocks):
            assert await post_due_clarifications(mock_db, redis, uuid7()) == 1

        assert redis.enqueue_job.call_args.args[:2] == ("send_telegram_message", 42)
        mocks["on_conversation_selected"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_the_daily_limit_holds_the_rest_back(self, mock_db):
        _, _, mocks = _env(row={}, asked_today=7)
        with patch.multiple(MODULE, **mocks):
            assert await post_due_clarifications(mock_db, AsyncMock(), uuid7()) == 0

        mocks["crud_conversations"].create.assert_not_awaited()
