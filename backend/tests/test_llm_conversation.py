"""Unit tests for core/llm/conversation.py: generate_conversation_reply reads THIS conversation's
history (scoped by conversation_id, ordered by seq, text turns only) and builds the exact message
ordering (system prompt -> optional memory block -> chronological history, latest turn appearing
exactly once) at tier="medium"; cleanup_expired_conversation_messages's db_delete call shape."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.app.core.llm import conversation
from src.app.core.llm.provider import LlmCompletionResult, LlmUsage

MODULE = "src.app.core.llm.conversation"


def _history_rows(user_id):
    """get_multi returns DESC (most-recent-first by seq); generate_conversation_reply reverses
    it back to chronological order before building the prompt."""
    return [
        {"role": "assistant", "content": "latest turn is most recent", "user_id": user_id},
        {"role": "user", "content": "how are you?", "user_id": user_id},
        {"role": "assistant", "content": "hi!", "user_id": user_id},
        {"role": "user", "content": "hello", "user_id": user_id},
    ]


class TestGenerateConversationReply:
    @pytest.mark.asyncio
    async def test_message_ordering_without_memory(self, mock_db):
        user_id, conversation_id = uuid4(), uuid4()
        rows = _history_rows(user_id)
        completion = LlmCompletionResult(
            text="a reply", model="m", provider="p", usage=LlmUsage(prompt_tokens=1, completion_tokens=1)
        )
        mock_llm_service = MagicMock()
        mock_llm_service.complete = AsyncMock(return_value=completion)

        with (
            patch(f"{MODULE}.crud_messages") as mock_crud,
            patch(f"{MODULE}.search_similar_memories", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.service.llm_service", mock_llm_service),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.crud_users") as mock_users,
            patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=None)),
        ):
            mock_crud.get_multi = AsyncMock(return_value={"data": rows})
            mock_users.get = AsyncMock(return_value={"id": user_id, "timezone": "UTC"})

            result = await conversation.generate_conversation_reply(mock_db, user_id, conversation_id)

        assert result.text == "a reply"
        assert result.briefing_pick is None
        # History is scoped to this conversation's text turns, ordered by seq.
        get_kwargs = mock_crud.get_multi.call_args.kwargs
        assert get_kwargs["conversation_id"] == conversation_id
        assert get_kwargs["user_id"] == user_id
        assert get_kwargs["type"] == "text"
        assert get_kwargs["sort_columns"] == "seq"

        call_kwargs = mock_llm_service.complete.call_args.kwargs
        assert call_kwargs["tier"] == "medium"

        messages = call_kwargs["messages"]
        assert messages[0].role == "system"
        history = messages[1:]
        assert [m.content for m in history] == [row["content"] for row in reversed(rows)]
        assert history[-1].content == "latest turn is most recent"
        assert sum(1 for m in history if m.content == "latest turn is most recent") == 1

    @pytest.mark.asyncio
    async def test_includes_memory_block_when_relevant_records_found(self, mock_db):
        user_id, conversation_id = uuid4(), uuid4()
        rows = _history_rows(user_id)
        completion = LlmCompletionResult(
            text="a reply", model="m", provider="p", usage=LlmUsage(prompt_tokens=1, completion_tokens=1)
        )
        mock_llm_service = MagicMock()
        mock_llm_service.complete = AsyncMock(return_value=completion)
        memory_record = MagicMock(summary="user prefers concise replies")

        with (
            patch(f"{MODULE}.crud_messages") as mock_crud,
            patch(f"{MODULE}.search_similar_memories", new=AsyncMock(return_value=[memory_record])),
            patch(f"{MODULE}.service.llm_service", mock_llm_service),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.crud_users") as mock_users,
            patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=None)),
        ):
            mock_crud.get_multi = AsyncMock(return_value={"data": rows})
            mock_users.get = AsyncMock(return_value={"id": user_id, "timezone": "UTC"})

            await conversation.generate_conversation_reply(mock_db, user_id, conversation_id)

        messages = mock_llm_service.complete.call_args.kwargs["messages"]
        assert messages[0].role == "system"
        assert messages[1].role == "system"
        assert "user prefers concise replies" in messages[1].content
        assert messages[2].content == "hello"  # chronological history starts right after the memory block

    @pytest.mark.asyncio
    async def test_open_goals_are_added_as_context(self, mock_db):
        """Required proof (h), chat half: the reply sees the user's open goals. Paused,
        dropped, done and deleted goals are excluded by `load_open_goals` itself
        (tests/test_goal_context.py), the only source of this list."""
        user_id, conversation_id = uuid4(), uuid4()
        completion = LlmCompletionResult(
            text="a reply", model="m", provider="p", usage=LlmUsage(prompt_tokens=1, completion_tokens=1)
        )
        mock_llm_service = MagicMock()
        mock_llm_service.complete = AsyncMock(return_value=completion)
        goals = [{"title": "Launch ClientPal", "horizon": "short_term"}, {"title": "Read more", "horizon": None}]

        with (
            patch(f"{MODULE}.crud_messages") as mock_crud,
            patch(f"{MODULE}.search_similar_memories", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.service.llm_service", mock_llm_service),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=goals)) as mock_load,
            patch(f"{MODULE}.crud_users") as mock_users,
            patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=None)),
        ):
            mock_crud.get_multi = AsyncMock(return_value={"data": _history_rows(user_id)})
            mock_users.get = AsyncMock(return_value={"id": user_id, "timezone": "UTC"})
            await conversation.generate_conversation_reply(mock_db, user_id, conversation_id)

        mock_load.assert_awaited_once_with(mock_db, user_id)
        messages = mock_llm_service.complete.call_args.kwargs["messages"]
        assert messages[1].role == "system"
        assert "- Launch ClientPal (short term)" in messages[1].content
        assert "- Read more" in messages[1].content
        assert messages[2].content == "hello"


def _todays_briefing(**overrides) -> dict:
    return {
        "id": uuid4(),
        "created_at": datetime(2026, 10, 7, 6, 0, tzinfo=UTC),
        "payload": {"what_changed": ["Sarah wants the proposal by Friday."]},
        "options": [
            {"id": "1", "label": "Deadline first", "detail": "Finish the intro."},
            {"id": "2", "label": "Momentum first", "detail": "Push ClientPal."},
        ],
        "resolved_at": None,
        "resolved_option_id": None,
        "resolved_text": None,
        "resolved_channel": None,
    } | overrides


class TestConversationSeesTodaysBriefing:
    """Required proof (g), typed half: while today's briefing is unanswered the same single call
    also returns whether the message picked a direction; otherwise the call is unchanged."""

    async def _reply(self, mock_db, briefing, completion_text):
        user_id, conversation_id = uuid4(), uuid4()
        completion = LlmCompletionResult(
            text=completion_text, model="m", provider="p", usage=LlmUsage(prompt_tokens=1, completion_tokens=1)
        )
        mock_llm_service = MagicMock()
        mock_llm_service.complete = AsyncMock(return_value=completion)
        with (
            patch(f"{MODULE}.crud_messages") as mock_crud,
            patch(f"{MODULE}.search_similar_memories", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.service.llm_service", mock_llm_service),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.crud_users") as mock_users,
            patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=briefing)),
        ):
            mock_crud.get_multi = AsyncMock(return_value={"data": _history_rows(user_id)})
            mock_users.get = AsyncMock(return_value={"id": user_id, "timezone": "Africa/Lagos"})
            reply = await conversation.generate_conversation_reply(mock_db, user_id, conversation_id)
        return reply, mock_llm_service.complete.call_args.kwargs

    @pytest.mark.asyncio
    async def test_unanswered_briefing_uses_structured_output_and_returns_the_pick(self, mock_db):
        draft = '{"reply": "Good call — start with the intro.", "briefing_pick": {"kind": "option", "option_id": "1"}}'
        reply, kwargs = await self._reply(mock_db, _todays_briefing(), draft)

        assert reply.text == "Good call — start with the intro."
        assert reply.briefing_pick is not None and reply.briefing_pick.option_id == "1"
        assert reply.briefing is not None
        assert kwargs["tier"] == "medium"
        assert kwargs["response_format"].name == "reply_to_user"
        system = [m.content for m in kwargs["messages"] if m.role == "system"]
        briefing_block = next(s for s in system if s.startswith("Today's morning briefing (sent 07:00)"))
        assert "[1] Deadline first — Finish the intro." in briefing_block
        assert "Status: waiting for the user's choice." in briefing_block
        assert conversation.BRIEFING_PICK_INSTRUCTIONS in system

    @pytest.mark.asyncio
    async def test_option_not_shown_is_dropped_but_the_reply_still_goes_out(self, mock_db):
        draft = '{"reply": "Sure.", "briefing_pick": {"kind": "option", "option_id": "7"}}'
        reply, _ = await self._reply(mock_db, _todays_briefing(), draft)
        assert reply.text == "Sure."
        assert reply.briefing_pick is None

    @pytest.mark.asyncio
    async def test_own_plan_pick(self, mock_db):
        draft = '{"reply": "Nice plan.", "briefing_pick": {"kind": "own_plan"}}'
        reply, _ = await self._reply(mock_db, _todays_briefing(), draft)
        assert reply.briefing_pick is not None and reply.briefing_pick.kind == "own_plan"

    @pytest.mark.asyncio
    async def test_answered_briefing_is_context_only_with_a_plain_call(self, mock_db):
        answered = _todays_briefing(
            resolved_at=datetime(2026, 10, 7, 7, 0, tzinfo=UTC), resolved_option_id="2", resolved_channel="telegram"
        )
        reply, kwargs = await self._reply(mock_db, answered, "plain reply")
        assert reply.text == "plain reply" and reply.briefing_pick is None
        assert "response_format" not in kwargs
        system = " ".join(m.content for m in kwargs["messages"] if m.role == "system")
        assert "Status: the user picked [2] Momentum first on Telegram." in system
        assert conversation.BRIEFING_PICK_INSTRUCTIONS not in system

    @pytest.mark.asyncio
    async def test_no_briefing_today_is_unchanged(self, mock_db):
        reply, kwargs = await self._reply(mock_db, None, "plain reply")
        assert reply.text == "plain reply" and reply.briefing is None
        assert "response_format" not in kwargs


class TestCleanupExpiredConversationMessages:
    @pytest.mark.asyncio
    async def test_deletes_rows_older_than_retention_window(self, mock_db):
        with (
            patch(f"{MODULE}.local_session", new=lambda: _FakeSessionCM(mock_db)),
            patch(f"{MODULE}.crud_conversation_messages") as mock_crud,
        ):
            mock_crud.db_delete = AsyncMock()

            await conversation.cleanup_expired_conversation_messages(ctx={})

        mock_crud.db_delete.assert_called_once()
        call_kwargs = mock_crud.db_delete.call_args.kwargs
        assert call_kwargs["db"] == mock_db
        assert call_kwargs["allow_multiple"] is True

        cutoff = call_kwargs["created_at__lt"]
        expected = datetime.now(UTC) - timedelta(days=7)
        assert abs((expected - cutoff).total_seconds()) < 5


class _FakeSessionCM:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *exc_info):
        return False
