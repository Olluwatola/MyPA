"""Unit tests for core/briefing/picks.py — required proof (g): tap and typed picks are saved
once and get a follow-up; a resolved briefing can't be re-picked; only today's briefing and
only a shown option count."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.briefing import picks
from src.app.schemas.conversation_message import BriefingPickDraft

MODULE = "src.app.core.briefing.picks"


def _user() -> dict:
    return {"id": uuid7(), "timezone": "UTC"}


def _briefing(briefing_date: date | None = None) -> dict:
    return {
        "id": uuid7(),
        "briefing_date": briefing_date or datetime.now(UTC).date(),
        "options": [{"id": "1", "label": "Deadline first"}, {"id": "2", "label": "Momentum first"}],
    }


class TestRecordBriefingPick:
    @pytest.mark.asyncio
    async def test_tap_accepted_enqueues_one_follow_up(self):
        briefing = _briefing()
        queue = AsyncMock()
        with patch(f"{MODULE}.resolve_feed_message", new=AsyncMock(return_value=True)) as mock_resolve:
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), briefing, option_id="2", text=None, channel="telegram", follow_up_queue=queue
            )
        assert outcome == "accepted"
        assert mock_resolve.call_args.kwargs == {"option_id": "2", "text": None, "channel": "telegram"}
        queue.enqueue_job.assert_awaited_once_with(
            "send_briefing_follow_up", str(briefing["id"]), _job_id=f"briefing-follow-up:{briefing['id']}"
        )

    @pytest.mark.asyncio
    async def test_already_answered_enqueues_nothing(self):
        queue = AsyncMock()
        with patch(f"{MODULE}.resolve_feed_message", new=AsyncMock(return_value=False)):
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), _briefing(), option_id="1", text=None, channel="in_app", follow_up_queue=queue
            )
        assert outcome == "already_answered"
        queue.enqueue_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_option_not_shown_is_refused_without_writing(self):
        with patch(f"{MODULE}.resolve_feed_message", new=AsyncMock()) as mock_resolve:
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), _briefing(), option_id="7", text=None, channel="in_app", follow_up_queue=None
            )
        assert outcome == "invalid_option"
        mock_resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_yesterdays_briefing_is_refused(self):
        old = _briefing(datetime.now(UTC).date() - timedelta(days=1))
        with patch(f"{MODULE}.resolve_feed_message", new=AsyncMock()) as mock_resolve:
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), old, option_id="1", text=None, channel="in_app", follow_up_queue=None
            )
        assert outcome == "not_today"
        mock_resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_free_text_needs_no_option(self):
        with patch(f"{MODULE}.resolve_feed_message", new=AsyncMock(return_value=True)) as mock_resolve:
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), _briefing(), option_id=None, text="Gym first", channel="in_app",
                follow_up_queue=None,
            )  # fmt: skip
        assert outcome == "accepted"
        assert mock_resolve.call_args.kwargs["text"] == "Gym first"


class TestApplyTypedPick:
    @pytest.mark.asyncio
    async def test_option_pick_keeps_the_users_words_and_stores_the_reply(self):
        briefing = _briefing()
        with (
            patch(f"{MODULE}.resolve_feed_message", new=AsyncMock(return_value=True)) as mock_resolve,
            patch(f"{MODULE}.crud_feed_messages") as mock_crud,
        ):
            mock_crud.create = AsyncMock()
            outcome = await picks.apply_typed_pick(
                MagicMock(),
                _user(),
                briefing,
                BriefingPickDraft(kind="option", option_id="1"),
                user_text="let's do the deadline one",
                reply_text="Good call — start with the intro.",
                channel="telegram",
            )
        assert outcome == "accepted"
        assert mock_resolve.call_args.kwargs == {
            "option_id": "1",
            "text": "let's do the deadline one",
            "channel": "telegram",
        }
        follow_up = mock_crud.create.call_args.kwargs["object"]
        assert follow_up.content == "Good call — start with the intro."
        assert follow_up.reply_to_id == briefing["id"]
        assert follow_up.role == "assistant" and follow_up.type == "text"

    @pytest.mark.asyncio
    async def test_own_plan_stores_only_the_words(self):
        with (
            patch(f"{MODULE}.resolve_feed_message", new=AsyncMock(return_value=True)) as mock_resolve,
            patch(f"{MODULE}.crud_feed_messages") as mock_crud,
        ):
            mock_crud.create = AsyncMock()
            await picks.apply_typed_pick(
                MagicMock(), _user(), _briefing(), BriefingPickDraft(kind="own_plan"),
                user_text="gym, then emails", reply_text="Nice.", channel="telegram",
            )  # fmt: skip
        assert mock_resolve.call_args.kwargs["option_id"] is None
        assert mock_resolve.call_args.kwargs["text"] == "gym, then emails"

    @pytest.mark.asyncio
    async def test_lost_race_stores_no_follow_up(self):
        with (
            patch(f"{MODULE}.resolve_feed_message", new=AsyncMock(return_value=False)),
            patch(f"{MODULE}.crud_feed_messages") as mock_crud,
        ):
            mock_crud.create = AsyncMock()
            outcome = await picks.apply_typed_pick(
                MagicMock(), _user(), _briefing(), BriefingPickDraft(kind="option", option_id="1"),
                user_text="1", reply_text="Ok", channel="telegram",
            )  # fmt: skip
        assert outcome == "already_answered"
        mock_crud.create.assert_not_called()


class TestSaveFollowUp:
    @pytest.mark.asyncio
    async def test_feed_row_and_chat_copy_in_one_transaction(self):
        briefing = {"id": uuid7(), "user_id": uuid7(), "resolved_channel": "telegram"}
        db = MagicMock()
        db.commit = AsyncMock()
        with (
            patch(f"{MODULE}.crud_feed_messages") as mock_feed,
            patch(f"{MODULE}.crud_conversation_messages") as mock_chat,
        ):
            mock_feed.create = AsyncMock()
            mock_chat.create = AsyncMock()
            await picks.save_follow_up(db, briefing, "Start now.")

        feed_kwargs = mock_feed.create.call_args.kwargs
        chat_kwargs = mock_chat.create.call_args.kwargs
        assert feed_kwargs["commit"] is False and chat_kwargs["commit"] is False
        assert feed_kwargs["object"].reply_to_id == briefing["id"]
        assert feed_kwargs["object"].channel == "telegram"
        assert chat_kwargs["object"].role == "assistant" and chat_kwargs["object"].content == "Start now."
        db.commit.assert_awaited_once()


class TestParseBriefingCallback:
    def test_round_trip(self):
        message_id = uuid7()
        assert picks.parse_briefing_callback(picks.briefing_callback_data(message_id, "2")) == (message_id, "2")
        assert len(picks.briefing_callback_data(message_id, "3").encode()) <= 64

    @pytest.mark.parametrize("data", ["notion_goal:abc", "brf:not-a-uuid:1", f"brf:{uuid7()}", f"brf:{uuid7()}:"])
    def test_bad_data(self, data):
        assert picks.parse_briefing_callback(data) is None
