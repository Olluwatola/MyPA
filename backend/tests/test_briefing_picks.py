"""Unit tests for core/briefing/picks.py — required proof (g): tap and typed picks are saved
once and get a follow-up; a resolved briefing can't be re-picked; only today's briefing (by its
conversation's date) and only a shown option count."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.briefing import picks
from src.app.schemas.message import BriefingPickDraft

MODULE = "src.app.core.briefing.picks"


def _user() -> dict:
    return {"id": uuid7(), "timezone": "UTC"}


def _briefing(conversation_id=None) -> dict:
    return {
        "id": uuid7(),
        "conversation_id": conversation_id or uuid7(),
        "options": [{"id": "1", "label": "Deadline first"}, {"id": "2", "label": "Momentum first"}],
    }


def _conv(briefing_date) -> dict:
    return {"briefing_date": briefing_date}


class TestRecordBriefingPick:
    @pytest.mark.asyncio
    async def test_tap_accepted_enqueues_one_follow_up(self):
        briefing = _briefing()
        queue = AsyncMock()
        with (
            patch(f"{MODULE}.resolve_message", new=AsyncMock(return_value=True)) as mock_resolve,
            patch(f"{MODULE}.crud_conversations") as mock_conv,
        ):
            mock_conv.get = AsyncMock(return_value=_conv(datetime.now(UTC).date()))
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
        with (
            patch(f"{MODULE}.resolve_message", new=AsyncMock(return_value=False)),
            patch(f"{MODULE}.crud_conversations") as mock_conv,
        ):
            mock_conv.get = AsyncMock(return_value=_conv(datetime.now(UTC).date()))
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), _briefing(), option_id="1", text=None, channel="in_app", follow_up_queue=queue
            )
        assert outcome == "already_answered"
        queue.enqueue_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_option_not_shown_is_refused_without_writing(self):
        with (
            patch(f"{MODULE}.resolve_message", new=AsyncMock()) as mock_resolve,
            patch(f"{MODULE}.crud_conversations") as mock_conv,
        ):
            mock_conv.get = AsyncMock(return_value=_conv(datetime.now(UTC).date()))
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), _briefing(), option_id="7", text=None, channel="in_app", follow_up_queue=None
            )
        assert outcome == "invalid_option"
        mock_resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_yesterdays_briefing_is_refused(self):
        with (
            patch(f"{MODULE}.resolve_message", new=AsyncMock()) as mock_resolve,
            patch(f"{MODULE}.crud_conversations") as mock_conv,
        ):
            mock_conv.get = AsyncMock(return_value=_conv(datetime.now(UTC).date() - timedelta(days=1)))
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), _briefing(), option_id="1", text=None, channel="in_app", follow_up_queue=None
            )
        assert outcome == "not_today"
        mock_resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_gone_conversation_is_refused(self):
        with (
            patch(f"{MODULE}.resolve_message", new=AsyncMock()) as mock_resolve,
            patch(f"{MODULE}.crud_conversations") as mock_conv,
        ):
            mock_conv.get = AsyncMock(return_value=None)
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), _briefing(), option_id="1", text=None, channel="in_app", follow_up_queue=None
            )
        assert outcome == "not_today"
        mock_resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_free_text_needs_no_option(self):
        with (
            patch(f"{MODULE}.resolve_message", new=AsyncMock(return_value=True)) as mock_resolve,
            patch(f"{MODULE}.crud_conversations") as mock_conv,
        ):
            mock_conv.get = AsyncMock(return_value=_conv(datetime.now(UTC).date()))
            outcome = await picks.record_briefing_pick(
                MagicMock(), _user(), _briefing(), option_id=None, text="Gym first", channel="in_app",
                follow_up_queue=None,
            )  # fmt: skip
        assert outcome == "accepted"
        assert mock_resolve.call_args.kwargs["text"] == "Gym first"


class TestApplyTypedPick:
    @pytest.mark.asyncio
    async def test_option_pick_keeps_the_users_words(self):
        """The chat reply is the follow-up — the caller stores it; apply_typed_pick only records the
        pick, so there is no separate follow-up write here anymore."""
        briefing = _briefing()
        with (
            patch(f"{MODULE}.resolve_message", new=AsyncMock(return_value=True)) as mock_resolve,
            patch(f"{MODULE}.crud_conversations") as mock_conv,
            patch(f"{MODULE}.capture_briefing_correction", new=AsyncMock(return_value=None)),
        ):
            mock_conv.get = AsyncMock(return_value=_conv(datetime.now(UTC).date()))
            outcome = await picks.apply_typed_pick(
                MagicMock(),
                _user(),
                briefing,
                BriefingPickDraft(kind="option", option_id="1"),
                user_text="let's do the deadline one",
                channel="telegram",
            )
        assert outcome is None  # no standing rule in it
        assert mock_resolve.call_args.kwargs == {
            "option_id": "1",
            "text": "let's do the deadline one",
            "channel": "telegram",
        }

    @pytest.mark.asyncio
    async def test_own_plan_stores_only_the_words(self):
        with (
            patch(f"{MODULE}.resolve_message", new=AsyncMock(return_value=True)) as mock_resolve,
            patch(f"{MODULE}.crud_conversations") as mock_conv,
            patch(f"{MODULE}.capture_briefing_correction", new=AsyncMock(return_value=None)) as mock_capture,
        ):
            mock_conv.get = AsyncMock(return_value=_conv(datetime.now(UTC).date()))
            await picks.apply_typed_pick(
                MagicMock(), _user(), _briefing(), BriefingPickDraft(kind="own_plan"),
                user_text="gym, then emails, and stop surfacing standups", channel="telegram",
            )  # fmt: skip
        assert mock_resolve.call_args.kwargs["option_id"] is None
        assert mock_resolve.call_args.kwargs["text"] == "gym, then emails, and stop surfacing standups"
        # An accepted typed reply is run through correction capture (§2b).
        mock_capture.assert_awaited_once()
        assert mock_capture.await_args.args[2] == "gym, then emails, and stop surfacing standups"

    @pytest.mark.asyncio
    async def test_lost_race_returns_already_answered(self):
        with (
            patch(f"{MODULE}.resolve_message", new=AsyncMock(return_value=False)),
            patch(f"{MODULE}.crud_conversations") as mock_conv,
        ):
            mock_conv.get = AsyncMock(return_value=_conv(datetime.now(UTC).date()))
            outcome = await picks.apply_typed_pick(
                MagicMock(), _user(), _briefing(), BriefingPickDraft(kind="option", option_id="1"),
                user_text="1", channel="telegram",
            )  # fmt: skip
        assert outcome is None


class TestSaveFollowUp:
    @pytest.mark.asyncio
    async def test_writes_one_threaded_message_in_the_conversation(self):
        briefing = {"id": uuid7(), "user_id": uuid7(), "conversation_id": uuid7(), "resolved_channel": "telegram"}
        with patch(f"{MODULE}.crud_messages") as mock_crud:
            mock_crud.create = AsyncMock()
            await picks.save_follow_up(MagicMock(), briefing, "Start now.")

        obj = mock_crud.create.call_args.kwargs["object"]
        assert obj.reply_to_id == briefing["id"]
        assert obj.conversation_id == briefing["conversation_id"]
        assert obj.channel == "telegram"
        assert obj.role == "assistant" and obj.type == "text" and obj.content == "Start now."


class TestParseBriefingCallback:
    def test_round_trip(self):
        message_id = uuid7()
        assert picks.parse_briefing_callback(picks.briefing_callback_data(message_id, "2")) == (message_id, "2")
        assert len(picks.briefing_callback_data(message_id, "3").encode()) <= 64

    @pytest.mark.parametrize("data", ["notion_goal:abc", "brf:not-a-uuid:1", f"brf:{uuid7()}", f"brf:{uuid7()}:"])
    def test_bad_data(self, data):
        assert picks.parse_briefing_callback(data) is None
