"""Unit tests for the Notion clarification escalation (core/notion/clarification.py) after fold
#6: an insufficient-context block opens a dedicated `clarification` conversation and asks there,
instead of a one-shot question with goal quick-pick buttons. The old one-shot resolver and the
`notion_goal:` callback are gone."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.notion.clarification import escalate_insufficient_context, post_due_clarifications

MODULE = "src.app.core.notion.clarification"


def _rows(rows):
    result = MagicMock()
    result.all.return_value = rows
    result.first.return_value = rows[0] if rows else None
    return result


def _env(*, row=None, link=None, open_line=False, listed_today=0, queued=(), gone=()):
    """`queued` are block ids; those in `gone` were deleted in Notion."""
    rows = [(uuid7(), block_id, "page-1") for block_id in queued]
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_rows([]), _rows([1] if open_line else []), _rows(rows)])

    async def block(token, block_id):
        return SimpleNamespace(plain_text=f"text of {block_id}", raw={"archived": block_id in gone})

    mocks = {
        "crud_notion_block_sync": MagicMock(get=AsyncMock(return_value=row), update=AsyncMock()),
        "crud_telegram_link": MagicMock(get=AsyncMock(return_value=link)),
        "crud_conversations": MagicMock(
            count=AsyncMock(return_value=listed_today),
            create=AsyncMock(return_value={"id": uuid7(), "created_at": datetime.now(UTC)}),
        ),
        "crud_messages": MagicMock(create=AsyncMock(return_value={"id": uuid7()})),
        "crud_users": MagicMock(get=AsyncMock(return_value={"timezone": "UTC"})),
        "crud_notion_connection": MagicMock(get=AsyncMock(return_value={"access_token": "enc"})),
        "crud_ai_access_audits": MagicMock(create=AsyncMock()),
        "crud_ai_decision_logs": MagicMock(create=AsyncMock()),
        "decrypt_token": MagicMock(return_value="tok"),
        "get_block": block,
        "get_page_title": AsyncMock(return_value="Launch"),
        "on_conversation_selected": AsyncMock(),
        "cache": MagicMock(client=None),
    }
    return db, mocks


class TestEscalateInsufficientContext:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("field", ["clarification_requested_at", "clarification_summary"])
    async def test_a_block_already_asked_or_queued_is_left_alone(self, mock_db, field):
        _, mocks = _env(row={field: "x"})
        with patch.multiple(MODULE, **mocks):
            await escalate_insufficient_context(mock_db, uuid7(), uuid7(), "summary")

        mocks["crud_notion_block_sync"].update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_unclear_block_is_queued_not_posted(self, mock_db):
        _, mocks = _env(row={"id": 1})
        with patch.multiple(MODULE, **mocks):
            await escalate_insufficient_context(mock_db, uuid7(), uuid7(), "ship it")

        queued = mocks["crud_notion_block_sync"].update.await_args.kwargs["object"]
        assert queued == {"clarification_summary": "ship it"}
        mocks["crud_conversations"].create.assert_not_awaited()


class TestPostDueClarifications:
    @pytest.mark.asyncio
    async def test_one_numbered_list_without_the_deleted_block(self):
        db, mocks = _env(queued=["a", "b", "c"], gone=["b"])
        redis = AsyncMock()
        with patch.multiple(MODULE, **mocks):
            assert await post_due_clarifications(db, redis, uuid7()) == 2

        message = mocks["crud_messages"].create.call_args.kwargs["object"]
        assert "1. “text of a” (Launch)\n2. “text of c” (Launch)" in message.content
        assert message.channel == "in_app"
        created = mocks["crud_conversations"].create.return_value["created_at"]
        stamps = [
            call.kwargs["object"].get("clarification_requested_at")
            for call in mocks["crud_notion_block_sync"].update.await_args_list
        ]
        assert [s - created for s in stamps if s] == [timedelta(microseconds=1), timedelta(microseconds=2)]
        assert mocks["crud_ai_access_audits"].create.await_count == 3
        assert mocks["crud_ai_decision_logs"].create.call_args.kwargs["object"].tools[0]["ids"] == ["a", "c"]
        redis.enqueue_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_with_telegram_it_is_sent_there_too(self):
        db, mocks = _env(link={"id": uuid7(), "telegram_chat_id": 42}, queued=["a"])
        redis = AsyncMock()
        with patch.multiple(MODULE, **mocks):
            assert await post_due_clarifications(db, redis, uuid7()) == 1

        assert redis.enqueue_job.call_args.args[:2] == ("send_telegram_message", 42)
        mocks["on_conversation_selected"].assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("held", [{"open_line": True}, {"listed_today": 1}])
    async def test_no_new_list_while_one_is_open_or_already_sent_today(self, held):
        db, mocks = _env(queued=["a"], **held)
        with patch.multiple(MODULE, **mocks):
            assert await post_due_clarifications(db, AsyncMock(), uuid7()) == 0

        mocks["crud_conversations"].create.assert_not_awaited()
