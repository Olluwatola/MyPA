"""Unit tests for core/chat/routing.py — the pure resolver's priority chain, the get-or-create
terminal, and the three head transitions (Feature 1.10.5, plan §4.3). The real two-session
idempotency of get-or-create is the live smoke test, not here (same split as test_feed_resolution)."""

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastcrud.exceptions.http_exceptions import NotFoundException
from sqlalchemy.dialects import postgresql
from uuid6 import uuid7

from src.app.core.chat import routing

NOW = datetime(2026, 11, 26, 9, 0, tzinfo=UTC)


def _user():
    return {"id": uuid7(), "timezone": "UTC"}


def _conv(**over):
    base = {
        "id": uuid7(),
        "user_id": uuid7(),
        "kind": "daily_briefing",
        "title": "2026-11-26",
        "briefing_date": date(2026, 11, 26),
        "last_activity_at": NOW,
        "created_at": NOW,
        "updated_at": None,
    }
    base.update(over)
    return base


class TestResolveTargetConversation:
    @pytest.mark.asyncio
    async def test_in_app_requested_owned_returns_it(self):
        user, conv = _user(), _conv()
        with (
            patch.object(routing, "crud_conversations") as crud,
            patch.object(routing, "get_or_create_todays_conversation", new=AsyncMock()) as goc,
        ):
            crud.get = AsyncMock(return_value=conv)
            result = await routing.resolve_target_conversation(
                MagicMock(), user, "in_app", requested_conversation_id=conv["id"], now_utc=NOW
            )
        assert result is conv
        goc.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_in_app_requested_not_owned_raises(self):
        with patch.object(routing, "crud_conversations") as crud:
            crud.get = AsyncMock(return_value=None)
            with pytest.raises(NotFoundException):
                await routing.resolve_target_conversation(
                    MagicMock(), _user(), "in_app", requested_conversation_id=uuid7(), now_utc=NOW
                )

    @pytest.mark.asyncio
    async def test_telegram_prefers_active_over_last_messaged(self):
        user = _user()
        active_id, last_id = uuid7(), uuid7()
        active_conv = _conv(id=active_id)
        link = {"active_conversation_id": active_id, "last_messaged_conversation_id": last_id}
        with (
            patch.object(routing, "crud_conversations") as crud,
            patch.object(routing, "get_or_create_todays_conversation", new=AsyncMock()) as goc,
        ):
            crud.get = AsyncMock(return_value=active_conv)
            result = await routing.resolve_target_conversation(
                MagicMock(), user, "telegram", telegram_link=link, now_utc=NOW
            )
        assert result is active_conv
        assert crud.get.await_args_list[0].kwargs["id"] == active_id  # active checked first
        goc.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_telegram_falls_to_last_messaged_when_no_active(self):
        last_id = uuid7()
        last_conv = _conv(id=last_id)
        link = {"active_conversation_id": None, "last_messaged_conversation_id": last_id}
        with (
            patch.object(routing, "crud_conversations") as crud,
            patch.object(routing, "get_or_create_todays_conversation", new=AsyncMock()) as goc,
        ):
            crud.get = AsyncMock(return_value=last_conv)
            result = await routing.resolve_target_conversation(
                MagicMock(), _user(), "telegram", telegram_link=link, now_utc=NOW
            )
        assert result is last_conv
        assert crud.get.await_args_list[0].kwargs["id"] == last_id
        goc.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_telegram_stale_head_falls_through_to_today(self):
        """active points at a conversation that no longer resolves (e.g. Phase-2 delete) → the chain
        falls through to today's conversation rather than failing."""
        today = _conv()
        link = {"active_conversation_id": uuid7(), "last_messaged_conversation_id": None}
        with (
            patch.object(routing, "crud_conversations") as crud,
            patch.object(routing, "get_or_create_todays_conversation", new=AsyncMock(return_value=today)) as goc,
        ):
            crud.get = AsyncMock(return_value=None)  # head no longer resolves
            result = await routing.resolve_target_conversation(
                MagicMock(), _user(), "telegram", telegram_link=link, now_utc=NOW
            )
        assert result is today
        goc.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_telegram_no_link_uses_today(self):
        today = _conv()
        with patch.object(routing, "get_or_create_todays_conversation", new=AsyncMock(return_value=today)) as goc:
            result = await routing.resolve_target_conversation(MagicMock(), _user(), "telegram", now_utc=NOW)
        assert result is today
        goc.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_in_app_no_requested_id_uses_today(self):
        today = _conv()
        with patch.object(routing, "get_or_create_todays_conversation", new=AsyncMock(return_value=today)) as goc:
            result = await routing.resolve_target_conversation(MagicMock(), _user(), "in_app", now_utc=NOW)
        assert result is today
        goc.assert_awaited_once()


class TestGetOrCreateTodaysConversation:
    @pytest.mark.asyncio
    async def test_returns_existing_without_locking_or_creating(self):
        user, existing = _user(), _conv()
        db = MagicMock()
        db.execute = AsyncMock()
        with (
            patch.object(routing, "_todays_daily_conversation", new=AsyncMock(return_value=existing)),
            patch.object(routing, "crud_conversations") as crud,
        ):
            crud.create = AsyncMock()
            result = await routing.get_or_create_todays_conversation(db, user, NOW)
        assert result is existing
        db.execute.assert_not_awaited()  # no user-row lock taken
        crud.create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_creates_todays_daily_under_lock_when_absent(self):
        user, created = _user(), _conv()
        db = MagicMock()
        db.execute = AsyncMock()
        with (
            patch.object(routing, "_todays_daily_conversation", new=AsyncMock(side_effect=[None, None])),
            patch.object(routing, "crud_conversations") as crud,
        ):
            crud.create = AsyncMock(return_value=created)
            result = await routing.get_or_create_todays_conversation(db, user, NOW)

        assert result is created
        # The user row was locked before creating.
        assert db.execute.await_count == 1
        lock_sql = str(db.execute.await_args.args[0].compile(dialect=postgresql.dialect()))
        assert "FOR UPDATE" in lock_sql
        obj = crud.create.await_args.kwargs["object"]
        assert obj.kind == "daily_briefing"
        assert obj.briefing_date == date(2026, 11, 26)
        assert obj.title == "2026-11-26"
        assert obj.user_id == user["id"]


class TestHeadTransitions:
    @pytest.mark.asyncio
    async def test_on_user_sent_in_app_bumps_only_conversation(self):
        db = MagicMock()
        db.execute = AsyncMock()
        conv_id = uuid7()
        await routing.on_user_sent(db, conv_id, NOW)
        assert db.execute.await_count == 1
        sql = str(db.execute.await_args.args[0].compile(dialect=postgresql.dialect()))
        assert sql.startswith("UPDATE conversation SET last_activity_at")

    @pytest.mark.asyncio
    async def test_on_user_sent_telegram_also_sets_last_messaged(self):
        db = MagicMock()
        db.execute = AsyncMock()
        conv_id, link_id = uuid7(), uuid7()
        await routing.on_user_sent(db, conv_id, NOW, telegram_link_id=link_id)
        assert db.execute.await_count == 2
        sqls = [str(c.args[0].compile(dialect=postgresql.dialect())) for c in db.execute.await_args_list]
        assert sqls[0].startswith("UPDATE conversation SET last_activity_at")
        assert sqls[1].startswith("UPDATE telegram_link SET last_messaged_conversation_id")

    @pytest.mark.asyncio
    async def test_on_conversation_selected_sets_active(self):
        db = MagicMock()
        db.execute = AsyncMock()
        await routing.on_conversation_selected(db, uuid7(), uuid7())
        sql = str(db.execute.await_args.args[0].compile(dialect=postgresql.dialect()))
        assert sql.startswith("UPDATE telegram_link SET active_conversation_id")

    @pytest.mark.asyncio
    async def test_on_reset_clears_active(self):
        db = MagicMock()
        db.execute = AsyncMock()
        await routing.on_reset(db, uuid7())
        stmt = db.execute.await_args.args[0]
        sql = str(stmt.compile(dialect=postgresql.dialect()))
        assert sql.startswith("UPDATE telegram_link SET active_conversation_id")
        assert stmt.compile().params["active_conversation_id"] is None
