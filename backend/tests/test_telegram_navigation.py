"""Unit tests for core/telegram/navigation.py (B-13): the /chats list + pagination, opening a
conversation (sets the active head, shows its turns oldest-first + an Older button), and /reset."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.telegram import navigation

MODULE = "src.app.core.telegram.navigation"


class _FakeSessionCM:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *exc_info):
        return False


def fake_local_session(db):
    return lambda: _FakeSessionCM(db)


def _conv(title="2026-11-26"):
    return {"id": uuid7(), "title": title, "briefing_date": None, "kind": "user_started"}


class TestRenderChatsPage:
    @pytest.mark.asyncio
    async def test_empty_first_page(self):
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.get_multi = AsyncMock(return_value={"data": []})
            msg, keyboard = await navigation.render_chats_page(MagicMock(), uuid7(), 0)
        assert msg == navigation.NO_CONVERSATIONS_MESSAGE and keyboard is None

    @pytest.mark.asyncio
    async def test_lists_rows_with_open_buttons(self):
        rows = [_conv("a"), _conv("b")]
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.get_multi = AsyncMock(return_value={"data": rows})
            _, keyboard = await navigation.render_chats_page(MagicMock(), uuid7(), 0)
        kb = keyboard["inline_keyboard"]
        assert [r[0]["text"] for r in kb] == ["a", "b"]
        assert kb[0][0]["callback_data"] == f"chats:open:{rows[0]['id']}"

    @pytest.mark.asyncio
    async def test_pagination_buttons_and_probe_row_dropped(self):
        rows = [_conv() for _ in range(navigation.NAV_PAGE_SIZE + 1)]  # one extra -> has_more
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.get_multi = AsyncMock(return_value={"data": rows})
            _, keyboard = await navigation.render_chats_page(MagicMock(), uuid7(), 1)
        kb = keyboard["inline_keyboard"]
        nav_row = {b["text"]: b["callback_data"] for b in kb[-1]}
        assert nav_row["◀"] == "chats:page:0"
        assert nav_row["▶"] == "chats:page:2"
        assert len(kb) == navigation.NAV_PAGE_SIZE + 1  # NAV_PAGE_SIZE rows + the nav row


class TestRenderConversation:
    @pytest.mark.asyncio
    async def test_not_owned_is_gone(self):
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.get = AsyncMock(return_value=None)
            msg, keyboard = await navigation.render_conversation(MagicMock(), uuid7(), uuid7())
        assert msg == navigation.CONVERSATION_GONE_MESSAGE and keyboard is None

    @pytest.mark.asyncio
    async def test_formats_turns_oldest_first_with_older_button(self):
        conv = _conv("Today")
        # DESC from the db (newest first); render reverses to oldest-first for reading.
        msgs = [{"role": "assistant", "content": f"m{i}", "seq": 100 - i} for i in range(navigation.NAV_PAGE_SIZE + 1)]
        with patch(f"{MODULE}.crud_conversations") as cc, patch(f"{MODULE}.crud_messages") as cm:
            cc.get = AsyncMock(return_value=conv)
            cm.get_multi = AsyncMock(return_value={"data": msgs})
            text, keyboard = await navigation.render_conversation(MagicMock(), uuid7(), conv["id"])
        lines = text.split("\n")
        assert lines[0] == "Today"
        assert lines[1].startswith("MyPA: ")
        older = keyboard["inline_keyboard"][0][0]
        assert older["text"] == "⬆️ Older"
        oldest_shown_seq = min(m["seq"] for m in msgs[: navigation.NAV_PAGE_SIZE])
        assert older["callback_data"] == f"chats:open:{conv['id']}:{oldest_shown_seq}"

    @pytest.mark.asyncio
    async def test_older_page_filters_by_seq(self):
        conv = _conv()
        with patch(f"{MODULE}.crud_conversations") as cc, patch(f"{MODULE}.crud_messages") as cm:
            cc.get = AsyncMock(return_value=conv)
            cm.get_multi = AsyncMock(return_value={"data": []})
            await navigation.render_conversation(MagicMock(), uuid7(), conv["id"], before_seq=50)
        assert cm.get_multi.call_args.kwargs["seq__lt"] == 50


class TestProcessTelegramCommand:
    @pytest.mark.asyncio
    async def test_chats_sends_the_list(self):
        keyboard = {"inline_keyboard": []}
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(MagicMock())),
            patch(f"{MODULE}.render_chats_page", new=AsyncMock(return_value=("Your conversations:", keyboard))),
        ):
            ctx = {"redis": AsyncMock()}
            await navigation.process_telegram_command(ctx, str(uuid7()), 42, "/chats")
        ctx["redis"].enqueue_job.assert_awaited_once_with("send_telegram_message", 42, "Your conversations:", keyboard)

    @pytest.mark.asyncio
    async def test_reset_clears_active_and_confirms(self):
        db = MagicMock()
        db.commit = AsyncMock()
        link_id = uuid7()
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(db)),
            patch(f"{MODULE}.crud_telegram_link") as mock_link,
            patch(f"{MODULE}.on_reset", new=AsyncMock()) as mock_reset,
        ):
            mock_link.get = AsyncMock(return_value={"id": link_id})
            ctx = {"redis": AsyncMock()}
            await navigation.process_telegram_command(ctx, str(uuid7()), 42, "/reset")
        mock_reset.assert_awaited_once_with(db, link_id)
        ctx["redis"].enqueue_job.assert_awaited_once_with("send_telegram_message", 42, navigation.RESET_MESSAGE)


class TestHandleNavCallback:
    @pytest.mark.asyncio
    async def test_page_renders_the_requested_page(self):
        with (
            patch(f"{MODULE}.telegram_answer_callback_query", new=AsyncMock()) as mock_answer,
            patch(f"{MODULE}.local_session", new=fake_local_session(MagicMock())),
            patch(f"{MODULE}.render_chats_page", new=AsyncMock(return_value=("list", None))) as mock_render,
        ):
            ctx = {"redis": AsyncMock()}
            await navigation.handle_nav_callback(ctx, str(uuid7()), 42, "cq-1", "chats:page:2")
        mock_answer.assert_awaited_once_with("cq-1")
        assert mock_render.await_args.args[2] == 2
        ctx["redis"].enqueue_job.assert_awaited_once_with("send_telegram_message", 42, "list", None)

    @pytest.mark.asyncio
    async def test_open_sets_active_head_then_renders(self):
        conv_id, link_id = uuid7(), uuid7()
        db = MagicMock()
        db.commit = AsyncMock()
        with (
            patch(f"{MODULE}.telegram_answer_callback_query", new=AsyncMock()),
            patch(f"{MODULE}.local_session", new=fake_local_session(db)),
            patch(f"{MODULE}.crud_telegram_link") as mock_link,
            patch(f"{MODULE}.on_conversation_selected", new=AsyncMock()) as mock_select,
            patch(f"{MODULE}.render_conversation", new=AsyncMock(return_value=("turns", None))) as mock_render,
        ):
            mock_link.get = AsyncMock(return_value={"id": link_id})
            ctx = {"redis": AsyncMock()}
            await navigation.handle_nav_callback(ctx, str(uuid7()), 42, "cq-1", f"chats:open:{conv_id}")
        mock_select.assert_awaited_once_with(db, link_id, conv_id)
        assert mock_render.await_args.args[3] is None  # before_seq

    @pytest.mark.asyncio
    async def test_open_older_does_not_reselect(self):
        conv_id = uuid7()
        with (
            patch(f"{MODULE}.telegram_answer_callback_query", new=AsyncMock()),
            patch(f"{MODULE}.local_session", new=fake_local_session(MagicMock())),
            patch(f"{MODULE}.on_conversation_selected", new=AsyncMock()) as mock_select,
            patch(f"{MODULE}.render_conversation", new=AsyncMock(return_value=("older", None))) as mock_render,
        ):
            ctx = {"redis": AsyncMock()}
            await navigation.handle_nav_callback(ctx, str(uuid7()), 42, "cq-1", f"chats:open:{conv_id}:50")
        mock_select.assert_not_awaited()
        assert mock_render.await_args.args[3] == 50

    @pytest.mark.asyncio
    async def test_unparseable_data_is_a_no_op(self):
        with (
            patch(f"{MODULE}.telegram_answer_callback_query", new=AsyncMock()),
            patch(f"{MODULE}.local_session", new=fake_local_session(MagicMock())),
        ):
            ctx = {"redis": AsyncMock()}
            await navigation.handle_nav_callback(ctx, str(uuid7()), 42, "cq-1", "chats:page:notanint")
        ctx["redis"].enqueue_job.assert_not_awaited()
