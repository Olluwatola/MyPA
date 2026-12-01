"""Unit tests for core/briefing/jobs.py — required proofs (a) enqueued once the local time
passes and never twice a day (deterministic job id + the user-row-lock guard), (d) a Notion
error doesn't block the briefing, (e) a calendar failure still sends (inputs are gathered and
saved regardless — see test_briefing_inputs.py for the calendar half), (f) the Telegram switch
and the on/off switch, (i) an empty day gets a short briefing with no LLM call; plus the
follow-up job and the worker registration."""

from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from arq import Retry
from sqlalchemy.dialects import postgresql
from uuid6 import uuid7

from src.app.core.briefing import jobs
from src.app.core.llm.conversation import ConversationReply
from src.app.schemas.briefing import BriefingDirectionDraft, BriefingDraft
from src.app.schemas.message import BriefingPayload, WhatChangedItem

MODULE = "src.app.core.briefing.jobs"


class _FakeSessionCM:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *exc_info):
        return False


def fake_local_session(db):
    return lambda: _FakeSessionCM(db)


def _due_user(**overrides) -> dict:
    """Due right now: UTC, briefing time midnight, never sent."""
    return {
        "id": uuid7(),
        "timezone": "UTC",
        "briefing_enabled": True,
        "briefing_time": time(0, 0),
        "last_briefing_sent_at": None,
        "briefing_telegram_enabled": True,
    } | overrides


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _draft() -> BriefingDraft:
    return BriefingDraft(
        what_changed=[WhatChangedItem(text="Sarah asked for the proposal by Friday.")],
        directions=[
            BriefingDirectionDraft(label="Deadline first", detail="Finish the proposal intro first."),
            BriefingDirectionDraft(label="Momentum first", detail="Push the ClientPal landing page."),
        ],
    )


def _payload() -> BriefingPayload:
    return BriefingPayload(
        what_changed=[], quiet_day=True, changes_since=datetime.now(UTC), calendar_status="ok", calendar=[]
    )


class TestEnqueueDueBriefings:
    def _db_with_users(self, users: list[dict]) -> MagicMock:
        db = MagicMock()
        result = MagicMock()
        result.mappings.return_value.all.return_value = users
        db.execute = AsyncMock(return_value=result)
        return db

    @pytest.mark.asyncio
    async def test_enqueues_only_due_users_with_deterministic_id(self):
        due = _due_user()
        not_yet = _due_user(briefing_time=time(23, 59, 59))
        sent = _due_user(last_briefing_sent_at=datetime.now(UTC))
        redis = AsyncMock()
        with patch(f"{MODULE}.local_session", new=fake_local_session(self._db_with_users([due, not_yet, sent]))):
            await jobs.enqueue_due_briefings({"redis": redis})

        redis.enqueue_job.assert_awaited_once()
        args, kwargs = redis.enqueue_job.call_args
        assert args == ("run_morning_briefing", str(due["id"]), _today())
        assert kwargs["_job_id"] == f"briefing:{due['id']}:{_today()}:0000"

    @pytest.mark.asyncio
    async def test_second_tick_uses_the_same_job_id(self):
        """(a) two ticks before the job ran: same `_job_id`, which ARQ treats as a no-op."""
        due = _due_user()
        redis = AsyncMock()
        with patch(f"{MODULE}.local_session", new=fake_local_session(self._db_with_users([due]))):
            await jobs.enqueue_due_briefings({"redis": redis})
            await jobs.enqueue_due_briefings({"redis": redis})
        ids = {c.kwargs["_job_id"] for c in redis.enqueue_job.call_args_list}
        assert len(ids) == 1

    @pytest.mark.asyncio
    async def test_one_bad_user_does_not_stop_the_loop(self):
        broken = _due_user(briefing_time=None)  # comparing None raises
        good = _due_user()
        redis = AsyncMock()
        with patch(f"{MODULE}.local_session", new=fake_local_session(self._db_with_users([broken, good]))):
            await jobs.enqueue_due_briefings({"redis": redis})
        redis.enqueue_job.assert_awaited_once()
        assert redis.enqueue_job.call_args.args[1] == str(good["id"])


class _BriefingRun:
    """Patches every collaborator of `run_morning_briefing`."""

    def __init__(self, user: dict | None, *, empty_day: bool = False, saved: dict | None = None):
        self.user = user
        self.saved = saved if saved is not None else {
            "id": uuid7(), "conversation_id": uuid7(), "content": "Your briefing", "options": []
        }  # fmt: skip
        self.db = MagicMock()
        self.patches = {
            "local_session": patch(f"{MODULE}.local_session", new=fake_local_session(self.db)),
            "crud_users": patch(f"{MODULE}.crud_users"),
            "reconcile": patch(f"{MODULE}.reconcile_notion_for_user", new=AsyncMock(return_value=True)),
            "gather": patch(f"{MODULE}.gather_briefing_inputs", new=AsyncMock(return_value=MagicMock())),
            "prefs": patch(f"{MODULE}.load_preferences", new=AsyncMock(return_value=[])),
            "corrections": patch(f"{MODULE}.load_briefing_corrections", new=AsyncMock(return_value=[])),
            "empty": patch(f"{MODULE}.is_empty_day", return_value=empty_day),
            "llm": patch(f"{MODULE}.call_briefing_llm", new=AsyncMock(return_value=_draft())),
            "reflect": patch(f"{MODULE}.reflect_briefing", new=AsyncMock(return_value=_draft())),
            "audit": patch(f"{MODULE}.record_briefing_audit", new=AsyncMock()),
            "compose": patch(f"{MODULE}.compose_briefing", return_value=("text", _payload(), None)),
            "save": patch(f"{MODULE}._save_briefing", new=AsyncMock(return_value=self.saved)),
            "deliver": patch(f"{MODULE}._deliver_to_telegram", new=AsyncMock()),
        }

    def __enter__(self):
        self.mocks = {name: p.__enter__() for name, p in self.patches.items()}
        self.mocks["crud_users"].get = AsyncMock(return_value=self.user)
        return self.mocks

    def __exit__(self, *exc_info):
        for p in reversed(self.patches.values()):
            p.__exit__(*exc_info)


class TestRunMorningBriefing:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "user",
        [
            None,
            _due_user(briefing_enabled=False),
            _due_user(briefing_time=time(23, 59, 59)),
            _due_user(last_briefing_sent_at=datetime.now(UTC)),
        ],
    )
    async def test_not_due_anymore_returns_before_any_work(self, user):
        """Turned off, time moved later, or already sent since the enqueue (f: the on/off switch)."""
        with _BriefingRun(user) as m:
            await jobs.run_morning_briefing({"redis": AsyncMock(), "job_try": 1}, str(uuid7()), _today())
        m["reconcile"].assert_not_awaited()
        m["llm"].assert_not_awaited()
        m["save"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_zone_changed_since_enqueue_returns(self):
        with _BriefingRun(_due_user()) as m:
            await jobs.run_morning_briefing({"redis": AsyncMock(), "job_try": 1}, str(uuid7()), "2001-01-01")
        m["save"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_happy_path_saves_then_delivers(self):
        user = _due_user()
        calls: list[str] = []
        with _BriefingRun(user) as m:
            m["save"].side_effect = lambda *a, **k: calls.append("save") or {
                "id": uuid7(), "conversation_id": uuid7(), "options": []
            }  # fmt: skip
            m["deliver"].side_effect = lambda *a, **k: calls.append("deliver")
            await jobs.run_morning_briefing({"redis": AsyncMock(), "job_try": 1}, str(user["id"]), _today())
        m["reconcile"].assert_awaited_once()
        m["llm"].assert_awaited_once()
        assert calls == ["save", "deliver"]  # in-app copy committed before anything goes to Telegram
        assert m["save"].call_args.args[2] == "text"  # (db, user_id, content, payload, options, now)

    @pytest.mark.asyncio
    async def test_notion_error_does_not_block_the_briefing(self):
        """(d)"""
        with _BriefingRun(_due_user()) as m:
            m["reconcile"].side_effect = RuntimeError("Notion is down")
            await jobs.run_morning_briefing({"redis": AsyncMock(), "job_try": 1}, str(uuid7()), _today())
        m["save"].assert_awaited_once()
        m["deliver"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_notion_only_on_first_try(self):
        with _BriefingRun(_due_user()) as m:
            await jobs.run_morning_briefing({"redis": AsyncMock(), "job_try": 2}, str(uuid7()), _today())
        m["reconcile"].assert_not_awaited()
        m["save"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_llm_failure_retries_and_saves_nothing(self):
        with _BriefingRun(_due_user()) as m:
            m["llm"].side_effect = RuntimeError("no key")
            with pytest.raises(Retry):
                await jobs.run_morning_briefing({"redis": AsyncMock(), "job_try": 1}, str(uuid7()), _today())
        m["save"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_empty_day_needs_no_llm_call(self):
        """(i)"""
        with _BriefingRun(_due_user(), empty_day=True) as m:
            await jobs.run_morning_briefing({"redis": AsyncMock(), "job_try": 1}, str(uuid7()), _today())
        m["llm"].assert_not_awaited()
        assert m["compose"].call_args.args[1] is None
        m["save"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_already_sent_by_another_worker_skips_delivery(self):
        with _BriefingRun(_due_user()) as m:
            m["save"].return_value = None
            await jobs.run_morning_briefing({"redis": AsyncMock(), "job_try": 1}, str(uuid7()), _today())
        m["deliver"].assert_not_awaited()


class TestSaveBriefing:
    def _db(self, last_sent_at, tz="UTC") -> MagicMock:
        db = MagicMock()
        locked = MagicMock()
        locked.one.return_value = SimpleNamespace(last_briefing_sent_at=last_sent_at, timezone=tz)
        db.execute = AsyncMock(return_value=locked)
        db.commit = AsyncMock()
        db.rollback = AsyncMock()
        return db

    @pytest.mark.asyncio
    async def test_locks_the_user_row_then_inserts_and_marks_sent(self):
        db = self._db(None)
        now = datetime.now(UTC)
        conv_id = uuid7()
        with (
            patch(f"{MODULE}.crud_messages") as mock_crud,
            patch(f"{MODULE}.get_or_create_todays_conversation", new=AsyncMock(return_value={"id": conv_id})),
        ):
            mock_crud.create = AsyncMock(return_value={"id": uuid7()})
            row = await jobs._save_briefing(db, uuid7(), "text", _payload(), None, now)

        lock_sql = str(db.execute.call_args_list[0].args[0].compile(dialect=postgresql.dialect()))
        assert "FOR UPDATE" in lock_sql
        created = mock_crud.create.call_args.kwargs
        assert created["commit"] is False
        assert created["object"].type == "briefing"
        assert created["object"].conversation_id == conv_id  # the day's conversation
        mark_sql = str(db.execute.call_args_list[1].args[0].compile(dialect=postgresql.dialect()))
        assert "UPDATE users SET" in mark_sql and "last_briefing_sent_at" in mark_sql
        db.commit.assert_awaited_once()
        assert row is not None

    @pytest.mark.asyncio
    async def test_second_worker_sees_the_send_and_writes_nothing(self):
        """(a) under two workers: after waiting on the lock, the second sees today's send."""
        now = datetime.now(UTC)
        db = self._db(now - timedelta(seconds=5))
        with patch(f"{MODULE}.crud_messages") as mock_crud:
            mock_crud.create = AsyncMock()
            row = await jobs._save_briefing(db, uuid7(), "text", _payload(), None, now)
        assert row is None
        mock_crud.create.assert_not_called()
        db.rollback.assert_awaited_once()
        db.commit.assert_not_awaited()


class TestDeliverToTelegram:
    def _row(self) -> dict:
        row_id = uuid7()
        return {
            "id": row_id,
            "conversation_id": uuid7(),
            "content": "Your briefing",
            "options": [{"id": "1", "label": "Deadline first"}, {"id": "2", "label": "Momentum first"}],
        }

    @pytest.mark.asyncio
    async def test_linked_and_on_sends_with_buttons(self):
        """(f), plus the proactive snap: the Telegram head is set to the briefing's conversation."""
        row = self._row()
        redis = AsyncMock()
        db = MagicMock()
        db.commit = AsyncMock()
        with (
            patch(f"{MODULE}.crud_telegram_link") as mock_link,
            patch(f"{MODULE}.on_conversation_selected", new=AsyncMock()) as mock_snap,
        ):
            mock_link.get = AsyncMock(return_value={"id": uuid7(), "telegram_chat_id": 42})
            await jobs._deliver_to_telegram(db, redis, _due_user(), row)
        assert mock_snap.await_args.args[2] == row["conversation_id"]
        args = redis.enqueue_job.call_args.args
        assert args[:3] == ("send_telegram_message", 42, "Your briefing")
        buttons = args[3]["inline_keyboard"]
        assert buttons == [
            [{"text": "1. Deadline first", "callback_data": f"brf:{row['id']}:1"}],
            [{"text": "2. Momentum first", "callback_data": f"brf:{row['id']}:2"}],
        ]
        assert all(len(b[0]["callback_data"].encode()) <= 64 for b in buttons)

    @pytest.mark.asyncio
    async def test_switch_off_sends_nothing(self):
        """(f) the feed copy was already saved; nothing goes to Telegram."""
        redis = AsyncMock()
        with patch(f"{MODULE}.crud_telegram_link") as mock_link:
            mock_link.get = AsyncMock(return_value={"telegram_chat_id": 42})
            await jobs._deliver_to_telegram(MagicMock(), redis, _due_user(briefing_telegram_enabled=False), self._row())
        redis.enqueue_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_not_linked_sends_nothing(self):
        redis = AsyncMock()
        with patch(f"{MODULE}.crud_telegram_link") as mock_link:
            mock_link.get = AsyncMock(return_value=None)
            await jobs._deliver_to_telegram(MagicMock(), redis, _due_user(), self._row())
        redis.enqueue_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_options_means_no_keyboard(self):
        redis = AsyncMock()
        row = self._row() | {"options": None}
        db = MagicMock()
        db.commit = AsyncMock()
        with (
            patch(f"{MODULE}.crud_telegram_link") as mock_link,
            patch(f"{MODULE}.on_conversation_selected", new=AsyncMock()),
        ):
            mock_link.get = AsyncMock(return_value={"id": uuid7(), "telegram_chat_id": 42})
            await jobs._deliver_to_telegram(db, redis, _due_user(), row)
        assert redis.enqueue_job.call_args.args[3] is None


def _resolved_briefing(channel: str = "telegram", option_id: str | None = "1") -> dict:
    return {
        "id": uuid7(),
        "user_id": uuid7(),
        "conversation_id": uuid7(),
        "resolved_at": datetime.now(UTC),
        "resolved_option_id": option_id,
        "resolved_text": None,
        "resolved_channel": channel,
        "options": [{"id": "1", "label": "Deadline first", "detail": "ship the invoice"}],
        "payload": {"calendar": []},
    }


class _FollowUpRun:
    def __init__(self, briefing: dict | None, *, exists: bool = False):
        self.db = MagicMock()
        self.briefing = briefing
        self.exists = exists
        self.patches = {
            "local_session": patch(f"{MODULE}.local_session", new=fake_local_session(self.db)),
            "feed": patch(f"{MODULE}.crud_messages"),
            "link": patch(f"{MODULE}.crud_telegram_link"),
            "agent": patch(
                f"{MODULE}.generate_chat_reply", new=AsyncMock(return_value=ConversationReply(text="Start the intro now.")),  # noqa: E501
            ),
            "save": patch(f"{MODULE}.save_follow_up", new=AsyncMock()),
        }

    def __enter__(self):
        m = {name: p.__enter__() for name, p in self.patches.items()}
        m["feed"].get = AsyncMock(return_value=self.briefing)
        m["feed"].exists = AsyncMock(return_value=self.exists)
        m["feed"].create = AsyncMock()
        m["link"].get = AsyncMock(return_value={"telegram_chat_id": 42})
        return m

    def __exit__(self, *exc_info):
        for p in reversed(self.patches.values()):
            p.__exit__(*exc_info)


class TestSendBriefingFollowUp:
    @pytest.mark.asyncio
    async def test_records_the_tap_as_a_user_turn_then_saves_and_sends(self):
        briefing = _resolved_briefing("telegram")
        redis = AsyncMock()
        with _FollowUpRun(briefing) as m:
            await jobs.send_briefing_follow_up({"redis": redis, "job_try": 1}, str(briefing["id"]))
        # the tapped direction became the user's turn (threaded to the briefing, not extracted)
        user_turn = m["feed"].create.call_args.kwargs["object"]
        assert user_turn.role == "user" and user_turn.reply_to_id == briefing["id"]
        assert user_turn.content == "Deadline first — ship the invoice"
        agent_args = m["agent"].await_args.args
        assert agent_args[1] == briefing["user_id"] and agent_args[2] == briefing["conversation_id"]
        m["save"].assert_awaited_once()
        assert m["save"].call_args.args[2] == "Start the intro now."
        redis.enqueue_job.assert_awaited_once_with("send_telegram_message", 42, "Start the intro now.", None)

    @pytest.mark.asyncio
    async def test_in_app_pick_is_not_sent_to_telegram(self):
        briefing = _resolved_briefing("in_app")
        redis = AsyncMock()
        with _FollowUpRun(briefing) as m:
            await jobs.send_briefing_follow_up({"redis": redis, "job_try": 1}, str(briefing["id"]))
        m["save"].assert_awaited_once()
        redis.enqueue_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_existing_follow_up_is_a_no_op(self):
        briefing = _resolved_briefing()
        with _FollowUpRun(briefing, exists=True) as m:
            await jobs.send_briefing_follow_up({"redis": AsyncMock(), "job_try": 1}, str(briefing["id"]))
        m["agent"].assert_not_awaited()
        m["save"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unresolved_briefing_is_a_no_op(self):
        briefing = _resolved_briefing() | {"resolved_at": None}
        with _FollowUpRun(briefing) as m:
            await jobs.send_briefing_follow_up({"redis": AsyncMock(), "job_try": 1}, str(briefing["id"]))
        m["save"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_agent_failure_retries_before_the_last_try(self):
        briefing = _resolved_briefing()
        with _FollowUpRun(briefing) as m:
            m["agent"].side_effect = RuntimeError("no key")
            with pytest.raises(Retry):
                await jobs.send_briefing_follow_up({"redis": AsyncMock(), "job_try": 1}, str(briefing["id"]))
        m["save"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_last_try_failure_sends_the_fixed_reply(self):
        """Q7: the pick was already saved; the user still gets an answer."""
        briefing = _resolved_briefing()
        redis = AsyncMock()
        with _FollowUpRun(briefing) as m:
            m["agent"].side_effect = RuntimeError("no key")
            await jobs.send_briefing_follow_up(
                {"redis": redis, "job_try": jobs.BRIEFING_FOLLOW_UP_MAX_TRIES}, str(briefing["id"])
            )
        assert m["save"].call_args.args[2] == "Got it — Deadline first. Good luck today."
        redis.enqueue_job.assert_awaited_once()

    def test_fallback_for_own_plan(self):
        assert jobs.fallback_follow_up(_resolved_briefing(option_id=None)) == (
            "Got it — I'll keep your plan in mind today."
        )


class TestWorkerRegistration:
    def test_briefing_jobs_are_registered(self):
        from src.app.core.worker import WorkerSettings

        by_name = {f.name: f for f in WorkerSettings.functions}
        assert by_name["run_morning_briefing"].timeout_s == 1800
        assert by_name["run_morning_briefing"].max_tries == 3
        assert by_name["send_briefing_follow_up"].max_tries == 3

        cron = next(c for c in WorkerSettings.cron_jobs if c.name == "cron:enqueue_due_briefings")
        assert cron.minute == set(range(0, 60, 5))
        assert cron.unique is True
