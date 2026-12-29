"""Unit tests for core/telegram/jobs.py's ARQ job functions:
`process_telegram_message` (routes to a conversation, both Message rows created with the right
conversation_id/role/channel/type, the send transition fires, extraction called with the right
source, an extraction failure doesn't block the reply) and `send_telegram_message` (failure
increments/sets the health columns and retries; success resets them)."""

from datetime import datetime
from unittest.mock import ANY, AsyncMock, patch

import httpx
import pytest
from arq import Retry
from uuid6 import uuid7

from src.app.core.llm.agent import AgentResult, AgentSuspended
from src.app.core.llm.conversation import ConversationReply
from src.app.core.telegram import jobs
from src.app.schemas.message import BriefingPickDraft

MODULE = "src.app.core.telegram.jobs"


class _FakeSessionCM:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *exc_info):
        return False


def fake_local_session(db):
    return lambda: _FakeSessionCM(db)


def _mock_cache_lock_available():
    """A mock `cache` module whose lock is always free — `.set(..., nx=True, ...)`
    returns truthy (lock acquired), matching real redis.asyncio's SET NX behavior."""
    mock_cache = AsyncMock()
    mock_cache.client.set = AsyncMock(return_value=True)
    mock_cache.client.delete = AsyncMock()
    return mock_cache


class TestProcessTelegramMessage:
    @pytest.mark.asyncio
    async def test_routes_stores_both_turns_and_sends_reply(self, mock_db):
        user_id, conversation_id, link_id = uuid7(), uuid7(), uuid7()
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.cache", new=_mock_cache_lock_available()) as mock_cache,
            patch(f"{MODULE}.crud_messages") as mock_crud,
            patch(f"{MODULE}.crud_users") as mock_users,
            patch(f"{MODULE}.crud_telegram_link") as mock_link,
            patch(f"{MODULE}.crud_agent_runs") as mock_runs,
            patch(
                f"{MODULE}.resolve_target_conversation",
                new=AsyncMock(return_value={"id": conversation_id, "kind": "user_started"}),
            ) as mock_resolve,
            patch(f"{MODULE}.on_user_sent", new=AsyncMock()) as mock_on_sent,
            patch(
                f"{MODULE}.generate_chat_reply", new=AsyncMock(return_value=ConversationReply(text="a reply"))
            ) as mock_reply,
        ):
            mock_crud.create = AsyncMock()
            mock_users.get = AsyncMock(return_value={"id": user_id, "timezone": "UTC"})
            mock_link.get = AsyncMock(return_value={"id": link_id, "telegram_chat_id": 42})
            mock_runs.get = AsyncMock(return_value=None)  # no pending ask → normal reply path
            ctx = {"redis": AsyncMock()}

            await jobs.process_telegram_message(ctx, str(user_id), 42, "hello there")

        mock_cache.client.set.assert_called_once_with("telegram_processing_lock:42", "1", nx=True, ex=600)
        mock_cache.client.delete.assert_called_once_with("telegram_processing_lock:42")

        # Routed via the resolver; the `send` transition fired with the link id.
        mock_resolve.assert_awaited_once()
        mock_on_sent.assert_awaited_once()
        assert mock_on_sent.await_args.kwargs["telegram_link_id"] == link_id

        assert mock_crud.create.call_count == 2
        first = mock_crud.create.call_args_list[0].kwargs["object"]
        assert first.role == "user" and first.channel == "telegram" and first.content == "hello there"
        assert first.conversation_id == conversation_id and first.type == "text"

        second = mock_crud.create.call_args_list[1].kwargs["object"]
        assert second.role == "assistant" and second.channel == "telegram" and second.content == "a reply"
        assert second.conversation_id == conversation_id

        mock_reply.assert_called_once_with(mock_db, user_id, conversation_id)
        # Memory extraction is enqueued (the debounce timer), not run inline, then the reply is sent.
        ctx["redis"].enqueue_job.assert_any_call(
            "run_conversation_extraction",
            str(conversation_id),
            _job_id=f"extract:{conversation_id}",
            _defer_by=300,
        )
        ctx["redis"].enqueue_job.assert_any_call("send_telegram_message", 42, "a reply", None)

    @pytest.mark.asyncio
    async def test_budget_cap_sends_fixed_limit_reply(self, mock_db):
        """A BudgetExceededError from the reply path is caught and the user still gets a reply —
        the fixed daily-limit message, stored and sent like any other (Feature 1.10.10.a)."""
        user_id, conversation_id, link_id = uuid7(), uuid7(), uuid7()
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.cache", new=_mock_cache_lock_available()),
            patch(f"{MODULE}.crud_messages") as mock_crud,
            patch(f"{MODULE}.crud_users") as mock_users,
            patch(f"{MODULE}.crud_telegram_link") as mock_link,
            patch(f"{MODULE}.crud_agent_runs") as mock_runs,
            patch(
                f"{MODULE}.resolve_target_conversation",
                new=AsyncMock(return_value={"id": conversation_id, "kind": "user_started"}),
            ),
            patch(f"{MODULE}.on_user_sent", new=AsyncMock()),
            patch(
                f"{MODULE}.generate_chat_reply",
                new=AsyncMock(side_effect=jobs.BudgetExceededError("capped")),
            ),
        ):
            mock_crud.create = AsyncMock()
            mock_users.get = AsyncMock(return_value={"id": user_id, "timezone": "UTC"})
            mock_link.get = AsyncMock(return_value={"id": link_id, "telegram_chat_id": 42})
            mock_runs.get = AsyncMock(return_value=None)
            ctx = {"redis": AsyncMock()}

            await jobs.process_telegram_message(ctx, str(user_id), 42, "hello there")

        assistant = mock_crud.create.call_args_list[1].kwargs["object"]
        assert assistant.role == "assistant" and assistant.content == jobs.DAILY_LIMIT_REPLY
        ctx["redis"].enqueue_job.assert_any_call("send_telegram_message", 42, jobs.DAILY_LIMIT_REPLY, None)

    @pytest.mark.asyncio
    async def test_clarification_turn_does_not_enqueue_extraction(self, mock_db):
        """A clarification reply resolves an existing Notion block, not the user's own commitments —
        so it never arms the extraction debounce (same precedent as not extracting assistant text)."""
        user_id, conversation_id = uuid7(), uuid7()
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.cache", new=_mock_cache_lock_available()),
            patch(f"{MODULE}.crud_messages") as mock_crud,
            patch(f"{MODULE}.crud_users") as mock_users,
            patch(f"{MODULE}.crud_telegram_link") as mock_link,
            patch(f"{MODULE}.crud_agent_runs") as mock_runs,
            patch(
                f"{MODULE}.resolve_target_conversation",
                new=AsyncMock(return_value={"id": conversation_id, "kind": "clarification"}),
            ),
            patch(f"{MODULE}.on_user_sent", new=AsyncMock()),
            patch(
                f"{MODULE}.generate_chat_reply", new=AsyncMock(return_value=ConversationReply(text="a reply"))
            ) as mock_reply,
        ):
            mock_crud.create = AsyncMock()
            mock_users.get = AsyncMock(return_value={"id": user_id, "timezone": "UTC"})
            mock_link.get = AsyncMock(return_value={"id": uuid7()})
            mock_runs.get = AsyncMock(return_value=None)
            ctx = {"redis": AsyncMock()}

            await jobs.process_telegram_message(ctx, str(user_id), 42, "it belongs to my launch goal")

        mock_reply.assert_called_once()
        # Only the reply send is enqueued — no extraction job for a clarification turn.
        ctx["redis"].enqueue_job.assert_called_once_with("send_telegram_message", 42, "a reply", None)

    @pytest.mark.asyncio
    async def test_lock_contention_defers_without_touching_db(self, mock_db):
        """When another worker already holds this chat's lock, the job must raise Retry
        immediately, before any DB write — proves the fix for the concurrent-processing
        race (two messages from the same chat racing on conversation history)."""
        mock_cache = AsyncMock()
        mock_cache.client.set = AsyncMock(return_value=False)  # lock NOT acquired
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.cache", new=mock_cache),
            patch(f"{MODULE}.crud_messages") as mock_crud,
        ):
            mock_crud.create = AsyncMock()
            with pytest.raises(Retry):
                await jobs.process_telegram_message({"redis": AsyncMock()}, str(uuid7()), 42, "hello there")

        mock_crud.create.assert_not_called()
        mock_cache.client.delete.assert_not_called()  # never acquired, so nothing to release


class TestSendTelegramMessage:
    @pytest.mark.asyncio
    async def test_success_resets_failure_columns(self, mock_db):
        link = {"id": uuid7(), "consecutive_failure_count": 3}
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.crud_telegram_link") as mock_crud,
            patch(f"{MODULE}.telegram_send_message", new=AsyncMock()),
        ):
            mock_crud.get = AsyncMock(return_value=link)
            mock_crud.update = AsyncMock()

            await jobs.send_telegram_message({"job_try": 1}, 42, "hi")

        mock_crud.update.assert_called_once_with(
            db=mock_db, object={"consecutive_failure_count": 0, "last_failure_at": None}, id=link["id"]
        )

    @pytest.mark.asyncio
    async def test_success_with_no_prior_failures_skips_update(self, mock_db):
        link = {"id": uuid7(), "consecutive_failure_count": 0}
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.crud_telegram_link") as mock_crud,
            patch(f"{MODULE}.telegram_send_message", new=AsyncMock()),
        ):
            mock_crud.get = AsyncMock(return_value=link)
            mock_crud.update = AsyncMock()

            await jobs.send_telegram_message({"job_try": 1}, 42, "hi")

        mock_crud.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_failure_increments_count_and_retries(self, mock_db):
        link = {"id": uuid7(), "consecutive_failure_count": 1}
        request = httpx.Request("POST", "https://example.com")
        http_error = httpx.HTTPStatusError("boom", request=request, response=httpx.Response(500, request=request))
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.crud_telegram_link") as mock_crud,
            patch(f"{MODULE}.telegram_send_message", new=AsyncMock(side_effect=http_error)),
        ):
            mock_crud.get = AsyncMock(return_value=link)
            mock_crud.update = AsyncMock()

            with pytest.raises(Retry):
                await jobs.send_telegram_message({"job_try": 1}, 42, "hi")

        update_kwargs = mock_crud.update.call_args.kwargs
        assert update_kwargs["object"]["consecutive_failure_count"] == 2
        assert isinstance(update_kwargs["object"]["last_failure_at"], datetime)

    @pytest.mark.asyncio
    async def test_transport_error_increments_count_and_retries(self, mock_db):
        """httpx.ConnectError (a network-level failure with no HTTP response at all) must
        be caught the same way as httpx.HTTPStatusError — proves the fix for the earlier
        bug where only HTTPStatusError was caught, so a transport failure propagated
        uncaught and ARQ silently never retried it despite max_tries=5."""
        link = {"id": uuid7(), "consecutive_failure_count": 1}
        transport_error = httpx.ConnectError("connection refused")
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.crud_telegram_link") as mock_crud,
            patch(f"{MODULE}.telegram_send_message", new=AsyncMock(side_effect=transport_error)),
        ):
            mock_crud.get = AsyncMock(return_value=link)
            mock_crud.update = AsyncMock()

            with pytest.raises(Retry):
                await jobs.send_telegram_message({"job_try": 1}, 42, "hi")

        update_kwargs = mock_crud.update.call_args.kwargs
        assert update_kwargs["object"]["consecutive_failure_count"] == 2
        assert isinstance(update_kwargs["object"]["last_failure_at"], datetime)

    @pytest.mark.asyncio
    async def test_unlinked_chat_still_attempts_send(self, mock_db):
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.crud_telegram_link") as mock_crud,
            patch(f"{MODULE}.telegram_send_message", new=AsyncMock()) as mock_send,
        ):
            mock_crud.get = AsyncMock(return_value=None)
            mock_crud.update = AsyncMock()

            await jobs.send_telegram_message({"job_try": 1}, 42, "hi")

        mock_send.assert_called_once_with(42, "hi", None)
        mock_crud.update.assert_not_called()


def _briefing_row(**overrides) -> dict:
    return {
        "id": uuid7(),
        "options": [{"id": "1", "label": "Deadline first"}, {"id": "2", "label": "Momentum first"}],
        "resolved_option_id": None,
    } | overrides


class TestBriefingCallback:
    """Required proof (g), tap half (Telegram button)."""

    async def _tap(self, outcome, briefing, after=None, data=None):
        user_id = uuid7()
        with (
            patch(f"{MODULE}.telegram_answer_callback_query", new=AsyncMock()) as mock_answer,
            patch(f"{MODULE}.local_session", new=fake_local_session(AsyncMock())),
            patch(f"{MODULE}.crud_messages") as mock_feed,
            patch(f"{MODULE}.crud_users") as mock_users,
            patch(f"{MODULE}.record_briefing_pick", new=AsyncMock(return_value=outcome)) as mock_pick,
        ):
            mock_feed.get = AsyncMock(side_effect=[briefing, after or briefing])
            mock_users.get = AsyncMock(return_value={"id": user_id, "timezone": "UTC"})
            redis = AsyncMock()
            message_id = briefing["id"] if briefing else uuid7()
            await jobs.process_telegram_callback(
                {"redis": redis}, str(user_id), 42, "cq-1", data or f"brf:{message_id}:2"
            )
        return mock_answer, mock_pick, mock_feed, redis

    @pytest.mark.asyncio
    async def test_tap_records_the_pick_with_a_follow_up_and_a_toast(self):
        briefing = _briefing_row()
        mock_answer, mock_pick, mock_feed, redis = await self._tap("accepted", briefing)
        kwargs = mock_pick.call_args.kwargs
        assert kwargs["option_id"] == "2" and kwargs["channel"] == "telegram"
        assert kwargs["follow_up_queue"] is redis
        assert mock_feed.get.call_args_list[0].kwargs["type"] == "briefing"  # only a briefing row can be tapped
        mock_answer.assert_called_once_with("cq-1", "Picked: Momentum first")

    @pytest.mark.asyncio
    async def test_second_tap_says_what_was_already_picked(self):
        briefing = _briefing_row()
        mock_answer, _, _, _ = await self._tap(
            "already_answered", briefing, after=briefing | {"resolved_option_id": "1"}
        )
        mock_answer.assert_called_once_with("cq-1", "You already picked: Deadline first")

    @pytest.mark.asyncio
    async def test_old_briefing_toast(self):
        mock_answer, _, _, _ = await self._tap("not_today", _briefing_row())
        mock_answer.assert_called_once_with("cq-1", jobs.PICK_TOASTS["not_today"])

    @pytest.mark.asyncio
    async def test_missing_or_foreign_briefing_is_not_picked(self):
        mock_answer, mock_pick, _, _ = await self._tap("accepted", None)
        mock_pick.assert_not_called()
        mock_answer.assert_called_once_with("cq-1", jobs.BRIEFING_GONE_TOAST)

    @pytest.mark.asyncio
    async def test_malformed_data_is_just_answered(self):
        mock_answer, mock_pick, mock_feed, _ = await self._tap("accepted", _briefing_row(), data="brf:nope")
        mock_pick.assert_not_called()
        mock_feed.get.assert_not_called()
        mock_answer.assert_called_once_with("cq-1")


class TestTypedBriefingPick:
    """Required proof (g), typed half on Telegram."""

    async def _message(self, reply, apply_side_effect=None):
        user_id, conversation_id, link_id = uuid7(), uuid7(), uuid7()
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(AsyncMock())),
            patch(f"{MODULE}.cache", new=_mock_cache_lock_available()),
            patch(f"{MODULE}.crud_messages") as mock_conv,
            patch(f"{MODULE}.crud_users") as mock_users,
            patch(f"{MODULE}.crud_telegram_link") as mock_link,
            patch(f"{MODULE}.crud_agent_runs") as mock_runs,
            patch(
                f"{MODULE}.resolve_target_conversation",
                new=AsyncMock(return_value={"id": conversation_id, "kind": "user_started"}),
            ),
            patch(f"{MODULE}.on_user_sent", new=AsyncMock()),
            patch(f"{MODULE}.generate_chat_reply", new=AsyncMock(return_value=reply)),
            patch(
                f"{MODULE}.apply_typed_pick", new=AsyncMock(side_effect=apply_side_effect, return_value=None)
            ) as mock_apply,
        ):
            mock_conv.create = AsyncMock()
            mock_users.get = AsyncMock(return_value={"id": user_id, "timezone": "UTC"})
            mock_link.get = AsyncMock(return_value={"id": link_id})
            mock_runs.get = AsyncMock(return_value=None)
            ctx = {"redis": AsyncMock()}
            await jobs.process_telegram_message(ctx, str(user_id), 42, "deadline one please")
        return mock_apply, mock_conv, ctx

    @pytest.mark.asyncio
    async def test_pick_in_the_reply_is_saved_and_the_reply_sent(self):
        briefing = _briefing_row()
        pick = BriefingPickDraft(kind="option", option_id="1")
        reply = ConversationReply(text="Good call — start the intro.", briefing=briefing, briefing_pick=pick)
        mock_apply, mock_conv, ctx = await self._message(reply)

        args, kwargs = mock_apply.call_args
        assert args[2] is briefing and args[3] is pick
        assert kwargs == {"user_text": "deadline one please", "channel": "telegram"}
        assert mock_conv.create.call_count == 2
        ctx["redis"].enqueue_job.assert_any_call("send_telegram_message", 42, "Good call — start the intro.", None)

    @pytest.mark.asyncio
    async def test_failed_pick_save_still_replies(self):
        reply = ConversationReply(
            text="Ok!", briefing=_briefing_row(), briefing_pick=BriefingPickDraft(kind="own_plan")
        )
        _, mock_conv, ctx = await self._message(reply, apply_side_effect=RuntimeError("db"))
        assert mock_conv.create.call_count == 2
        ctx["redis"].enqueue_job.assert_any_call("send_telegram_message", 42, "Ok!", None)

    @pytest.mark.asyncio
    async def test_no_pick_means_no_save(self):
        mock_apply, _, _ = await self._message(ConversationReply(text="hi", briefing=_briefing_row()))
        mock_apply.assert_not_called()


class TestNavCallbackRouting:
    @pytest.mark.asyncio
    async def test_chats_callback_routes_to_navigation(self):
        with patch(f"{MODULE}.handle_nav_callback", new=AsyncMock()) as mock_nav:
            await jobs.process_telegram_callback({"redis": AsyncMock()}, str(uuid7()), 42, "cq-1", "chats:page:0")
        mock_nav.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_scr_callback_routes_to_scouring_handler(self):
        with patch(f"{MODULE}._handle_scouring_callback", new=AsyncMock()) as mock_scouring:
            await jobs.process_telegram_callback({"redis": AsyncMock()}, str(uuid7()), 42, "cq-1", f"scr:{uuid7()}:1")
        mock_scouring.assert_awaited_once()


def _awaiting_run(user_id, conversation_id, tool="create_task") -> dict:
    return {
        "id": uuid7(),
        "user_id": user_id,
        "conversation_id": conversation_id,
        "status": "awaiting_confirmation",
        "state": {"remaining_calls": [{"name": tool, "arguments": {}}]},
    }


class TestAgentConfirm:
    @pytest.mark.asyncio
    async def test_confirm_tap_answers_and_enqueues_the_resume_job(self):
        run_id = uuid7()
        with (
            patch(f"{MODULE}.telegram_answer_callback_query", new=AsyncMock()) as answer,
            patch(f"{MODULE}.local_session", new=fake_local_session(AsyncMock())),
            patch(f"{MODULE}.answer_confirmation", new=AsyncMock(return_value="accepted")) as confirm,
        ):
            redis = AsyncMock()
            await jobs.process_telegram_callback({"redis": redis}, str(uuid7()), 42, "cq-1", f"agr:{run_id}:y")
        answer.assert_awaited_once_with("cq-1", "On it…")
        assert confirm.await_args.args[2] == run_id
        assert confirm.await_args.kwargs["option_id"] == "y"
        assert confirm.await_args.kwargs["chat_id"] == 42

    @pytest.mark.asyncio
    async def test_malformed_confirm_is_just_answered(self):
        with patch(f"{MODULE}.telegram_answer_callback_query", new=AsyncMock()) as answer:
            redis = AsyncMock()
            await jobs.process_telegram_callback({"redis": redis}, str(uuid7()), 42, "cq-1", "agr:not-a-uuid:y")
        answer.assert_awaited_once_with("cq-1")
        redis.enqueue_job.assert_not_awaited()

    async def _resume(self, decision, outcome, mock_db, run=None):
        run = run or _awaiting_run(uuid7(), uuid7()) | {"status": "running"}
        with (
            patch(f"{MODULE}.local_session", new=fake_local_session(mock_db)),
            patch(f"{MODULE}.crud_agent_runs") as runs,
            patch(f"{MODULE}.crud_messages") as msgs,
            patch(f"{MODULE}.load_tool_grants", new=AsyncMock(return_value=frozenset())),
            patch(f"{MODULE}.bind_turn_origin", new=AsyncMock()),
            patch(f"{MODULE}.tools_for_chat", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.today_message", new=AsyncMock(return_value=None)),
            patch(f"{MODULE}.resume_agent", new=AsyncMock(return_value=outcome)) as resume,
            patch(f"{MODULE}._grant_tool", new=AsyncMock()) as grant,
            patch(f"{MODULE}.confirmation_keyboard", return_value={"kb": 1}),
            patch(f"{MODULE}.post_confirmation", new=AsyncMock(return_value={"id": uuid7()})),
            patch(f"{MODULE}.mark_handled", new=AsyncMock()),
            patch(f"{MODULE}.publish_message", new=AsyncMock()),
            patch(f"{MODULE}.record_agent_decision", new=AsyncMock()),
        ):
            runs.get = AsyncMock(return_value=run)
            runs.update = AsyncMock()
            runs.create = AsyncMock(return_value={"id": uuid7()})
            msgs.create = AsyncMock()
            redis = AsyncMock()
            await jobs.resume_agent_run({"redis": redis}, str(run["user_id"]), 42, str(run["id"]), decision)
        return runs, msgs, resume, grant, redis

    @pytest.mark.asyncio
    async def test_yes_runs_the_write_stores_the_answer_and_sends(self, mock_db):
        runs, msgs, resume, grant, redis = await self._resume("y", AgentResult(text="Added it.", steps=2), mock_db)
        grant.assert_not_awaited()
        assert resume.call_args.kwargs["decision"] == "run"
        assert runs.update.call_args_list[-1].kwargs["object"] == {"status": "done"}
        assert msgs.create.call_args.kwargs["object"].content == "Added it."
        redis.enqueue_job.assert_awaited_once_with("send_telegram_message", 42, "Added it.", None)

    @pytest.mark.asyncio
    async def test_no_skips_the_write(self, mock_db):
        _, _, resume, grant, _ = await self._resume("n", AgentResult(text="Left it.", steps=2), mock_db)
        assert resume.call_args.kwargs["decision"] == "skip"
        grant.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_always_grants_the_tool_then_runs(self, mock_db):
        _, _, resume, grant, _ = await self._resume("a", AgentResult(text="Done.", steps=2), mock_db)
        grant.assert_awaited_once_with(mock_db, ANY, "create_task")
        assert resume.call_args.kwargs["decision"] == "run"

    @pytest.mark.asyncio
    async def test_suspending_again_re_persists_and_sends_a_new_keyboard(self, mock_db):
        again = AgentSuspended(tool_name="create_goal", arguments={}, label="Create goal?", state={"y": 2})
        runs, msgs, _, _, redis = await self._resume("y", again, mock_db)
        # A new run, so a button from the first question can't approve this one.
        assert runs.update.call_args_list[-1].kwargs["object"] == {"status": "done"}
        assert runs.create.await_args.kwargs["object"].state == {"y": 2}
        msgs.create.assert_not_awaited()
        redis.enqueue_job.assert_awaited_once_with("send_telegram_message", 42, "Create goal?", {"kb": 1})

    @pytest.mark.asyncio
    async def test_already_resolved_run_is_a_noop(self, mock_db):
        run = _awaiting_run(uuid7(), uuid7()) | {"status": "done"}
        _, msgs, resume, _, redis = await self._resume("y", AgentResult(text="x", steps=1), mock_db, run=run)
        resume.assert_not_awaited()
        msgs.create.assert_not_awaited()
        redis.enqueue_job.assert_not_awaited()


class TestPersistAndSendOutcomeRouting:
    """Feature Fb: `_persist_and_send_outcome` delivers by the answer's channel — chat_id=None (an
    in-app answer) publishes to SSE and does NOT send Telegram; a real chat_id sends Telegram, and
    publishes too (SSE is additive, the client dedupes by seq)."""

    async def _run(self, mock_db, chat_id):
        outcome = AgentResult(text="All set.", steps=1)
        stored = {"seq": 3, "id": uuid7(), "content": "All set."}
        cache = AsyncMock()  # cache.client truthy → publish path taken
        with (
            patch(f"{MODULE}.crud_agent_runs") as runs,
            patch(f"{MODULE}.crud_messages") as msgs,
            patch(f"{MODULE}.record_agent_decision", new=AsyncMock()),
            patch(f"{MODULE}.cache", new=cache),
            patch(f"{MODULE}.publish_message", new=AsyncMock()) as publish,
        ):
            runs.update = AsyncMock()
            msgs.create = AsyncMock(return_value=stored)
            redis = AsyncMock()
            await jobs._persist_and_send_outcome(
                {"redis": redis}, mock_db, uuid7(), chat_id, uuid7(), uuid7(), outcome
            )
        return msgs, publish, redis, stored

    @pytest.mark.asyncio
    async def test_in_app_answer_publishes_and_does_not_send_telegram(self, mock_db):
        msgs, publish, redis, stored = await self._run(mock_db, chat_id=None)
        assert msgs.create.call_args.kwargs["object"].channel == "in_app"
        publish.assert_awaited_once()
        assert publish.call_args.args[2] is stored
        redis.enqueue_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_telegram_answer_sends_and_also_publishes(self, mock_db):
        msgs, publish, redis, _ = await self._run(mock_db, chat_id=42)
        assert msgs.create.call_args.kwargs["object"].channel == "telegram"
        publish.assert_awaited_once()
        redis.enqueue_job.assert_awaited_once_with("send_telegram_message", 42, "All set.", None)
