"""Unit tests for core/feed/resolution.py — the atomic "answer once" write behind required
proof (g). The real two-session race is in the live smoke test (plan §15.2)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from uuid6 import uuid7

from src.app.core.feed.resolution import resolve_feed_message


def _db(returned_id) -> MagicMock:
    db = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = returned_id
    db.execute = AsyncMock(return_value=result)
    db.commit = AsyncMock()
    return db


class TestResolveFeedMessage:
    @pytest.mark.asyncio
    async def test_conditional_update_on_unanswered_own_row(self):
        message_id, user_id = uuid7(), uuid7()
        db = _db(message_id)
        accepted = await resolve_feed_message(db, message_id, user_id, option_id="2", text=None, channel="telegram")

        assert accepted is True
        sql = str(db.execute.call_args.args[0].compile(dialect=postgresql.dialect()))
        assert sql.startswith("UPDATE feed_message SET")
        assert "feed_message.resolved_at IS NULL" in sql
        assert "feed_message.user_id =" in sql
        assert "RETURNING feed_message.id" in sql
        params = db.execute.call_args.args[0].compile().params
        assert params["resolved_option_id"] == "2" and params["resolved_channel"] == "telegram"
        db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_already_answered_returns_false(self):
        db = _db(None)
        assert await resolve_feed_message(db, uuid7(), uuid7(), option_id="1", text=None, channel="in_app") is False
