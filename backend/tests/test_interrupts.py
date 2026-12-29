"""Unit tests for Feature 1.11 interrupts — the typed payload disambiguation, and (slices 3/4) the
persist + Telegram delivery of an `ask_user` suspension."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.api.v1.feed import write_feed_response
from src.app.core.llm.chat import ASK_CALLBACK_PREFIX, ask_keyboard
from src.app.core.telegram import jobs
from src.app.schemas.message import BriefingPayload, FeedOption, FeedResponseCreate, InterruptPayload, MessageRead

JOBS = "src.app.core.telegram.jobs"
FEED = "src.app.api.v1.feed"


def _message_row(**overrides) -> dict:
    return {
        "id": uuid7(),
        "seq": 1,
        "conversation_id": uuid7(),
        "role": "assistant",
        "type": "interrupt",
        "channel": "telegram",
        "content": "Which one?",
        "created_at": datetime.now(UTC),
    } | overrides


class TestPayloadUnion:
    def test_interrupt_payload_parses_back_as_interrupt(self):
        message = MessageRead(**_message_row(payload={"multiselect": True}))
        assert isinstance(message.payload, InterruptPayload)
        assert message.payload.multiselect is True

    def test_briefing_payload_still_parses_as_briefing(self):
        payload = {
            "what_changed": [],
            "quiet_day": True,
            "changes_since": datetime.now(UTC).isoformat(),
            "calendar_status": "ok",
            "calendar": [],
        }
        message = MessageRead(**_message_row(type="briefing", payload=payload))
        assert isinstance(message.payload, BriefingPayload)


class TestAskKeyboard:
    def test_single_is_one_button_per_option(self):
        run_id = uuid7()
        opts = [FeedOption(id="1", label="A"), FeedOption(id="2", label="B")]
        rows = ask_keyboard(run_id, opts, multiselect=False)["inline_keyboard"]
        assert [row[0]["text"] for row in rows] == ["A", "B"]
        assert rows[0][0]["callback_data"] == f"{ASK_CALLBACK_PREFIX}{run_id}:1"

    def test_multi_has_toggles_and_a_done_button(self):
        run_id = uuid7()
        opts = [FeedOption(id="1", label="A"), FeedOption(id="2", label="B")]
        rows = ask_keyboard(run_id, opts, multiselect=True)["inline_keyboard"]
        assert rows[0][0]["callback_data"] == f"{ASK_CALLBACK_PREFIX}{run_id}:tog:1"
        assert rows[-1][0]["callback_data"] == f"{ASK_CALLBACK_PREFIX}{run_id}:done"


def _interrupt_msg(multiselect: bool, options: list[dict]) -> dict:
    return {"id": uuid7(), "options": options, "payload": {"multiselect": multiselect}}


class TestAskAnswer:
    OPTS = [{"id": "1", "label": "A"}, {"id": "2", "label": "B"}]

    def test_single_tap_returns_the_label(self):
        assert jobs._ask_answer(_interrupt_msg(False, self.OPTS), ["1"], None) == "A"

    def test_single_free_text_returns_the_text(self):
        assert jobs._ask_answer(_interrupt_msg(False, self.OPTS), None, "my own") == "my own"

    def test_multi_returns_the_checked_labels(self):
        assert jobs._ask_answer(_interrupt_msg(True, self.OPTS), ["1", "2"], None) == ["A", "B"]

    def test_multi_composes_checks_with_free_text(self):
        assert jobs._ask_answer(_interrupt_msg(True, self.OPTS), ["1"], "and more") == ["A", "and more"]


class TestResumeAgentAsk:
    def _run(self, **overrides) -> dict:
        return {
            "id": uuid7(),
            "user_id": uuid7(),
            "conversation_id": uuid7(),
            "status": "awaiting_answer",
            "state": {"remaining_calls": [{"name": "ask_user"}]},
        } | overrides

    @pytest.mark.asyncio
    async def test_single_tap_resumes_with_the_chosen_label_and_resolves(self, mock_db):
        run = self._run()
        message = _interrupt_msg(False, [{"id": "1", "label": "A"}])
        from src.app.core.llm.agent import AgentResult

        with (
            patch(f"{JOBS}.local_session", new=lambda: _cm(mock_db)),
            patch(f"{JOBS}.crud_agent_runs") as runs,
            patch(f"{JOBS}.crud_messages") as msgs,
            patch(f"{JOBS}.resolve_message", new=AsyncMock()) as resolve,
            patch(f"{JOBS}.load_tool_grants", new=AsyncMock(return_value=frozenset())),
            patch(f"{JOBS}.bind_turn_origin", new=AsyncMock()),
            patch(f"{JOBS}.tools_for_chat", new=AsyncMock(return_value=[])),
            patch(f"{JOBS}.today_message", new=AsyncMock(return_value=None)),
            patch(f"{JOBS}.resume_agent", new=AsyncMock(return_value=AgentResult(text="ok", steps=2))) as resume,
            patch(f"{JOBS}._persist_and_send_outcome", new=AsyncMock()) as deliver,
        ):
            runs.get = AsyncMock(return_value=run)
            runs.update = AsyncMock()
            msgs.get = AsyncMock(return_value=message)
            await jobs.resume_agent_ask({"redis": AsyncMock()}, str(run["user_id"]), 42, str(run["id"]), ["1"], None)

        assert resume.call_args.kwargs["answer"] == "A"
        assert resolve.call_args.kwargs["option_id"] == "1" and resolve.call_args.kwargs["channel"] == "telegram"
        deliver.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_already_answered_run_is_a_noop(self, mock_db):
        run = self._run(status="running")
        with (
            patch(f"{JOBS}.local_session", new=lambda: _cm(mock_db)),
            patch(f"{JOBS}.crud_agent_runs") as runs,
            patch(f"{JOBS}.resume_agent", new=AsyncMock()) as resume,
        ):
            runs.get = AsyncMock(return_value=run)
            runs.update = AsyncMock()
            await jobs.resume_agent_ask({"redis": AsyncMock()}, str(run["user_id"]), 42, str(run["id"]), ["1"], None)
        resume.assert_not_awaited()


class _cm:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *exc):
        return False


class TestFreeTextWhilePending:
    @pytest.mark.asyncio
    async def test_typed_text_answers_the_pending_ask_instead_of_a_new_turn(self, mock_db):
        user_id, conversation_id, run_id = uuid7(), uuid7(), uuid7()
        cache = AsyncMock()
        cache.client.set = AsyncMock(return_value=True)
        cache.client.delete = AsyncMock()
        with (
            patch(f"{JOBS}.local_session", new=lambda: _cm(mock_db)),
            patch(f"{JOBS}.cache", new=cache),
            patch(f"{JOBS}.crud_messages") as msgs,
            patch(f"{JOBS}.crud_users") as users,
            patch(f"{JOBS}.crud_telegram_link") as link,
            patch(f"{JOBS}.crud_agent_runs") as runs,
            patch(
                f"{JOBS}.resolve_target_conversation",
                new=AsyncMock(return_value={"id": conversation_id, "kind": "user_started"}),
            ),
            patch(f"{JOBS}.on_user_sent", new=AsyncMock()),
            patch(f"{JOBS}.generate_chat_reply", new=AsyncMock()) as reply,
        ):
            msgs.create = AsyncMock()
            users.get = AsyncMock(return_value={"id": user_id, "timezone": "UTC"})
            link.get = AsyncMock(return_value={"id": uuid7()})
            runs.get = AsyncMock(return_value={"id": run_id, "status": "awaiting_answer"})
            ctx = {"redis": AsyncMock()}
            await jobs.process_telegram_message(ctx, str(user_id), 42, "my typed answer")

        reply.assert_not_called()  # the pending ask short-circuits normal chat
        ctx["redis"].enqueue_job.assert_called_once_with(
            "resume_agent_ask", str(user_id), 42, str(run_id), None, "my typed answer"
        )


class TestInAppInterruptAnswer:
    def _msg(self, **overrides) -> dict:
        return {
            "id": uuid7(),
            "user_id": uuid7(),
            "type": "interrupt",
            "agent_run_id": uuid7(),
            "options": [{"id": "1", "label": "A"}, {"id": "2", "label": "B"}],
            "payload": {"multiselect": False},
            "resolved_at": None,
        } | overrides

    @pytest.mark.asyncio
    async def test_single_answer_resolves_and_enqueues_the_resume(self, mock_db):
        """Feature Fb: an in-app answer resumes over SSE (chat_id=None), no Telegram link needed."""
        message = self._msg()
        user = {"id": message["user_id"]}
        with (
            patch(f"{FEED}.crud_messages") as msgs,
            patch(f"{FEED}.resolve_message", new=AsyncMock(return_value=True)) as resolve,
            patch(f"{FEED}.queue") as q,
        ):
            msgs.get = AsyncMock(side_effect=[message, message | {"resolved_option_id": "1"}])
            q.pool = AsyncMock()
            result = await write_feed_response(message["id"], FeedResponseCreate(option_id="1"), user, mock_db)

        assert result["accepted"] is True
        assert resolve.call_args.kwargs["channel"] == "in_app" and resolve.call_args.kwargs["option_id"] == "1"
        q.pool.enqueue_job.assert_awaited_once_with(
            "resume_agent_ask", str(user["id"]), None, str(message["agent_run_id"]), ["1"], None
        )

    @pytest.mark.asyncio
    async def test_unknown_option_is_rejected(self, mock_db):
        from src.app.core.exceptions.http_exceptions import BadRequestException

        message = self._msg()
        with patch(f"{FEED}.crud_messages") as msgs:
            msgs.get = AsyncMock(return_value=message)
            with pytest.raises(BadRequestException):
                await write_feed_response(
                    message["id"], FeedResponseCreate(option_id="9"), {"id": message["user_id"]}, mock_db
                )
