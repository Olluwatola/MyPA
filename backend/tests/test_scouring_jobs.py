"""Unit tests for Free-Time Scouring delivery (Feature 1.12, slices 3/4): compose, the scr: pick
recording, the scan orchestration (save/audit/deliver + the skip paths), and apply (calendar event +
task link, idempotent)."""

from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.scouring import jobs
from src.app.core.scouring.compose import REST_LABEL, compose_scouring
from src.app.core.scouring.picks import parse_scouring_callback, record_scouring_pick, scouring_callback_data

JOBS = "src.app.core.scouring.jobs"
PICKS = "src.app.core.scouring.picks"

GAP_START = datetime(2030, 12, 2, 10, 0, tzinfo=UTC)
GAP_END = datetime(2030, 12, 2, 11, 0, tzinfo=UTC)
# Awake round the clock and never at work, so the scan tests don't depend on when they run.
ALWAYS_AVAILABLE = {
    "awake_start": time(0), "awake_end": time(0), "work_start": time(9), "work_end": time(17), "work_days": []
}


class _CM:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *exc):
        return False


def _task(title: str, tid=None) -> dict:
    return {"id": tid or uuid7(), "title": title}


class TestComposeScouring:
    def test_builds_options_rest_last_with_the_task_mapping(self):
        deep, light = _task("Write the report"), _task("Reply to emails")
        buckets = {"deep": deep, "light": light, "ambient": None}
        content, payload, options = compose_scouring(GAP_START, GAP_END, buckets)

        labels = [o.label for o in options]
        assert labels[0] == "Write the report" and labels[1] == "Reply to emails"
        assert labels[-1] == REST_LABEL
        assert len(options) == 4  # deep, light, ambient-wellness, rest (≤4)
        assert payload.option_tasks[options[0].id] == deep["id"]
        assert payload.option_tasks[options[2].id] is None  # ambient wellness line, no task
        assert payload.option_tasks[options[-1].id] is None  # rest
        assert payload.gap_start == GAP_START and payload.gap_end == GAP_END

    def test_a_passive_task_fills_the_ambient_slot(self):
        buckets = {"deep": None, "light": None, "ambient": _task("Tidy")}
        _, payload, options = compose_scouring(GAP_START, GAP_END, buckets)
        assert [o.label for o in options] == ["Tidy", REST_LABEL]


class TestScouringCallbackData:
    def test_round_trip(self):
        message_id = uuid7()
        assert parse_scouring_callback(scouring_callback_data(message_id, "2")) == (message_id, "2")

    def test_wrong_prefix_is_none(self):
        assert parse_scouring_callback("brf:whatever:1") is None


def _message(option_tasks: dict) -> dict:
    return {
        "id": uuid7(),
        "options": [{"id": "1", "label": "A task"}, {"id": "2", "label": REST_LABEL}],
        "payload": {"option_tasks": option_tasks},
    }


class TestRecordScouringPick:
    @pytest.mark.asyncio
    async def test_task_option_resolves_and_enqueues_apply(self, mock_db):
        message = _message({"1": str(uuid7()), "2": None})
        queue = AsyncMock()
        with patch(f"{PICKS}.resolve_message", new=AsyncMock(return_value=True)) as resolve:
            outcome = await record_scouring_pick(
                mock_db, uuid7(), message, option_id="1", channel="telegram", apply_queue=queue
            )
        assert outcome == "accepted"
        resolve.assert_awaited_once()
        assert queue.enqueue_job.call_args.args[0] == "apply_scouring_choice"

    @pytest.mark.asyncio
    async def test_rest_option_resolves_without_a_calendar_write(self, mock_db):
        message = _message({"1": str(uuid7()), "2": None})
        queue = AsyncMock()
        with patch(f"{PICKS}.resolve_message", new=AsyncMock(return_value=True)):
            outcome = await record_scouring_pick(
                mock_db, uuid7(), message, option_id="2", channel="telegram", apply_queue=queue
            )
        assert outcome == "accepted"
        queue.enqueue_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_option_is_invalid(self, mock_db):
        message = _message({"1": None, "2": None})
        outcome = await record_scouring_pick(
            mock_db, uuid7(), message, option_id="9", channel="telegram", apply_queue=AsyncMock()
        )
        assert outcome == "invalid_option"

    @pytest.mark.asyncio
    async def test_second_tap_is_already_answered(self, mock_db):
        queue = AsyncMock()
        with patch(f"{PICKS}.resolve_message", new=AsyncMock(return_value=False)):
            outcome = await record_scouring_pick(
                mock_db, uuid7(), _message({"1": str(uuid7()), "2": None}), option_id="1",
                channel="telegram", apply_queue=queue,
            )
        assert outcome == "already_answered"
        queue.enqueue_job.assert_not_called()


class TestRunScouringScan:
    async def _run(self, mock_db, *, user=None, connection=None, gap=(GAP_START, GAP_END), open_tasks=None):
        user = (user or {
            "id": uuid7(), "scouring_enabled": True, "timezone": "UTC", "scouring_telegram_enabled": True
        }) | ALWAYS_AVAILABLE
        row = {"conversation_id": uuid7(), "id": uuid7(), "options": [], "content": "x"}
        if open_tasks is None:
            open_tasks = [{"effort_level": "deep_focus", "urgency": "high", "id": uuid7(), "title": "Deep"}]
        with (
            patch(f"{JOBS}.local_session", new=lambda: _CM(mock_db)),
            patch(f"{JOBS}.crud_users") as users,
            patch(f"{JOBS}.crud_integration_connections") as conns,
            patch(f"{JOBS}.get_valid_access_token", new=AsyncMock(return_value="tok")),
            patch(f"{JOBS}.calendar_list_events", new=AsyncMock(return_value=[])),
            patch(f"{JOBS}._first_unsuggested_gap", new=AsyncMock(return_value=gap)),
            patch(f"{JOBS}._load_open_tasks", new=AsyncMock(return_value=(open_tasks, 0))),
            patch(f"{JOBS}._save_scouring", new=AsyncMock(return_value=row)) as save,
            patch(f"{JOBS}.record_scouring_audit", new=AsyncMock()) as audit,
            patch(f"{JOBS}._deliver_scouring_to_telegram", new=AsyncMock()) as deliver,
        ):
            users.get = AsyncMock(return_value=user)
            conns.get = AsyncMock(return_value=connection if connection is not None else {"id": uuid7()})
            await jobs.run_scouring_scan({"redis": AsyncMock()}, str(user["id"]))
        return save, audit, deliver

    @pytest.mark.asyncio
    async def test_a_gap_with_candidates_saves_audits_and_delivers(self, mock_db):
        save, audit, deliver = await self._run(mock_db)
        save.assert_awaited_once()
        audit.assert_awaited_once()
        deliver.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_no_calendar_connection_does_nothing(self, mock_db):
        save, _, _ = await self._run(mock_db, connection=False)
        save.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_qualifying_gap_does_nothing(self, mock_db):
        save, _, _ = await self._run(mock_db, gap=None)
        save.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_task_fits_any_bucket_stays_silent(self, mock_db):
        save, _, _ = await self._run(mock_db, open_tasks=[])
        save.assert_not_called()

    @pytest.mark.asyncio
    async def test_scouring_disabled_user_does_nothing(self, mock_db):
        user = {"id": uuid7(), "scouring_enabled": False, "timezone": "UTC", "scouring_telegram_enabled": True}
        save, _, _ = await self._run(mock_db, user=user)
        save.assert_not_called()


class TestApplyScouringChoice:
    def _message(self, task_id) -> dict:
        return {
            "id": uuid7(),
            "user_id": uuid7(),
            "resolved_option_id": "1",
            "payload": {
                "option_tasks": {"1": str(task_id) if task_id else None},
                "gap_start": GAP_START.isoformat(),
                "gap_end": GAP_END.isoformat(),
            },
        }

    async def _apply(self, mock_db, message, task, scopes="https://www.googleapis.com/auth/calendar.events"):
        with (
            patch(f"{JOBS}.local_session", new=lambda: _CM(mock_db)),
            patch(f"{JOBS}.crud_messages") as msgs,
            patch(f"{JOBS}.crud_tasks") as tasks,
            patch(f"{JOBS}.crud_integration_connections") as conns,
            patch(f"{JOBS}.get_valid_access_token", new=AsyncMock(return_value="tok")),
            patch(f"{JOBS}.calendar_create_event", new=AsyncMock(return_value="evt-1")) as create,
            patch(f"{JOBS}.crud_telegram_link") as links,
        ):
            msgs.get = AsyncMock(return_value=message)
            tasks.get = AsyncMock(return_value=task)
            tasks.update = AsyncMock()
            conns.get = AsyncMock(return_value={"id": uuid7(), "scopes": scopes})
            msgs.create = AsyncMock(return_value={})
            links.get = AsyncMock(return_value=None)
            await jobs.apply_scouring_choice({}, str(message["id"]))
        return create, tasks

    @pytest.mark.asyncio
    async def test_creates_the_event_and_links_the_task(self, mock_db):
        tid = uuid7()
        task = {"id": tid, "title": "Deep work", "scheduled_event_id": None}
        create, tasks = await self._apply(mock_db, self._message(tid), task)
        assert create.call_args.args[1:] == (GAP_START, GAP_END, "Deep work")
        assert tasks.update.call_args.kwargs["object"] == {"scheduled_event_id": "evt-1"}

    @pytest.mark.asyncio
    async def test_a_long_gap_books_one_hour(self, mock_db):
        tid = uuid7()
        message = self._message(tid)
        message["payload"]["gap_end"] = (GAP_START + timedelta(hours=4)).isoformat()
        create, _ = await self._apply(mock_db, message, {"id": tid, "title": "x", "scheduled_event_id": None})
        assert create.call_args.args[2] - create.call_args.args[1] == timedelta(hours=1)

    @pytest.mark.asyncio
    async def test_without_the_permission_it_asks_to_reconnect(self, mock_db):
        tid = uuid7()
        message = self._message(tid) | {"conversation_id": uuid7()}
        task = {"id": tid, "title": "x", "scheduled_event_id": None}
        create, tasks = await self._apply(mock_db, message, task, scopes="")
        create.assert_not_called()
        tasks.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_rest_choice_creates_nothing(self, mock_db):
        create, tasks = await self._apply(mock_db, self._message(None), None)
        create.assert_not_called()
        tasks.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_already_scheduled_task_is_idempotent(self, mock_db):
        tid = uuid7()
        task = {"id": tid, "title": "X", "scheduled_event_id": "existing"}
        create, tasks = await self._apply(mock_db, self._message(tid), task)
        create.assert_not_called()
        tasks.update.assert_not_called()
