"""Unit tests for core/briefing/inputs.py — the "what changed" window, the caps on every list,
required proof (e) a Google Calendar failure (or no calendar) never stops the briefing, and
the goal-activity numbers."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.dialects import postgresql
from uuid6 import uuid7

from src.app.core.briefing import inputs
from src.app.core.config import settings

MODULE = "src.app.core.briefing.inputs"
LAGOS = ZoneInfo("Africa/Lagos")


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def _result(rows: list[dict]) -> MagicMock:
    result = MagicMock()
    result.mappings.return_value.all.return_value = rows
    result.scalar_one.return_value = len(rows)
    return result


class TestChangeWindowStart:
    def test_first_briefing_looks_back_24_hours(self):
        now = datetime(2026, 10, 7, 6, 0, tzinfo=UTC)
        assert inputs.change_window_start({"last_briefing_sent_at": None}, now) == now - timedelta(hours=24)

    def test_normal_day_is_since_the_last_briefing(self):
        now = datetime(2026, 10, 7, 6, 0, tzinfo=UTC)
        last = now - timedelta(days=1, minutes=3)
        assert inputs.change_window_start({"last_briefing_sent_at": last}, now) == last

    def test_long_gap_is_capped_at_7_days(self):
        now = datetime(2026, 10, 7, 6, 0, tzinfo=UTC)
        last = now - timedelta(days=30)
        assert inputs.change_window_start({"last_briefing_sent_at": last}, now) == now - timedelta(days=7)


class TestLoadChangeRecords:
    @pytest.mark.asyncio
    async def test_excludes_conversation_caps_and_cuts_summaries(self):
        db = MagicMock()
        db.execute = AsyncMock(
            return_value=_result([{"source_type": "email", "summary": "x" * 500, "created_at": datetime.now(UTC)}])
        )
        rows = await inputs._load_change_records(db, uuid7(), datetime.now(UTC))

        sql = _sql(db.execute.call_args.args[0])
        assert "source_type IN ('email', 'calendar', 'notion')" in sql
        assert "conversation" not in sql
        assert f"LIMIT {settings.BRIEFING_MAX_CHANGE_RECORDS}" in sql
        assert len(rows[0]["summary"]) == settings.BRIEFING_SUMMARY_MAX_CHARS
        assert rows[0]["summary"].endswith("…")


class TestLoadChangedItems:
    @pytest.mark.asyncio
    async def test_created_and_done_never_include_deleted(self):
        from src.app.models.task import Task

        db = MagicMock()
        db.execute = AsyncMock(return_value=_result([]))
        await inputs._load_changed_items(db, Task, uuid7(), datetime.now(UTC))

        created_sql, done_sql = (_sql(c.args[0]) for c in db.execute.call_args_list)
        assert "tasks.is_deleted IS false" in created_sql and "tasks.created_at >=" in created_sql
        assert "tasks.status = 'done'" in done_sql and "tasks.updated_at >=" in done_sql
        assert "tasks.is_deleted IS false" in done_sql


class TestLoadTodaysCalendar:
    LOCAL_NOW = datetime(2026, 10, 7, 7, 0, tzinfo=LAGOS)

    @pytest.mark.asyncio
    async def test_not_connected(self):
        with patch(f"{MODULE}.crud_integration_connections") as mock_conn:
            mock_conn.get = AsyncMock(return_value=None)
            status, events = await inputs._load_todays_calendar(MagicMock(), uuid7(), self.LOCAL_NOW)
        assert (status, events) == ("not_connected", [])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing", ["token", "list"])
    async def test_google_failure_is_failed_not_an_exception(self, failing):
        """(e)"""
        with (
            patch(f"{MODULE}.crud_integration_connections") as mock_conn,
            patch(
                f"{MODULE}.get_valid_access_token",
                new=AsyncMock(side_effect=RuntimeError("401") if failing == "token" else None, return_value="tok"),
            ),
            patch(
                f"{MODULE}.calendar_list_events",
                new=AsyncMock(side_effect=RuntimeError("503") if failing == "list" else None, return_value=[]),
            ),
        ):
            mock_conn.get = AsyncMock(return_value={"id": uuid7()})
            status, events = await inputs._load_todays_calendar(MagicMock(), uuid7(), self.LOCAL_NOW)
        assert (status, events) == ("failed", [])

    @pytest.mark.asyncio
    async def test_events_in_local_time_for_the_local_day(self):
        google_events = [
            {
                "summary": "Call with Acme",
                "start": {"dateTime": "2026-10-07T10:00:00Z"},
                "end": {"dateTime": "2026-10-07T11:00:00Z"},
            },
            {"summary": "Public holiday", "start": {"date": "2026-10-07"}, "end": {"date": "2026-10-08"}},
        ]
        with (
            patch(f"{MODULE}.crud_integration_connections") as mock_conn,
            patch(f"{MODULE}.get_valid_access_token", new=AsyncMock(return_value="tok")),
            patch(f"{MODULE}.calendar_list_events", new=AsyncMock(return_value=google_events)) as mock_list,
        ):
            mock_conn.get = AsyncMock(return_value={"id": uuid7()})
            status, events = await inputs._load_todays_calendar(MagicMock(), uuid7(), self.LOCAL_NOW)

        assert status == "ok"
        _, time_min, time_max = mock_list.call_args.args
        assert time_min == datetime(2026, 10, 6, 23, 0, tzinfo=UTC)  # 00:00 Lagos
        assert time_max == datetime(2026, 10, 7, 23, 0, tzinfo=UTC)
        assert events[0].start.hour == 11 and events[0].end.hour == 12  # Lagos is UTC+1
        assert events[1].all_day is True and events[1].start is None


class TestLoadOpenTasks:
    @pytest.mark.asyncio
    async def test_order_filters_and_goal_titles(self):
        goal_id = uuid7()
        rows = [
            {"title": "Send invoice", "due_date": date(2026, 10, 5), "urgency": "high", "effort_level": None,
             "source": "email", "goal_id": goal_id},
            {"title": "Clean up", "due_date": None, "urgency": "low", "effort_level": None, "source": "manual",
             "goal_id": uuid7()},
        ]  # fmt: skip
        db = MagicMock()
        db.execute = AsyncMock(return_value=_result(rows))
        tasks, not_shown = await inputs._load_open_tasks(db, uuid7(), {goal_id: "Grow revenue"})

        sql = _sql(db.execute.call_args.args[0])
        assert "tasks.status = 'open'" in sql and "tasks.is_deleted IS false" in sql
        assert "ORDER BY tasks.due_date ASC NULLS LAST, tasks.created_at DESC" in sql
        assert tasks[0]["goal_title"] == "Grow revenue"
        assert tasks[1]["goal_title"] is None  # a goal that isn't open shows no goal
        assert not_shown == 0
        assert db.execute.await_count == 1  # no count query below the cap

    @pytest.mark.asyncio
    async def test_cap_reports_how_many_were_not_shown(self):
        rows = [
            {"title": f"t{i}", "due_date": None, "urgency": "medium", "effort_level": None, "source": "manual",
             "goal_id": None}
            for i in range(settings.BRIEFING_MAX_OPEN_TASKS)
        ]  # fmt: skip
        count_result = MagicMock()
        count_result.scalar_one.return_value = settings.BRIEFING_MAX_OPEN_TASKS + 12
        db = MagicMock()
        db.execute = AsyncMock(side_effect=[_result(rows), count_result])
        tasks, not_shown = await inputs._load_open_tasks(db, uuid7(), {})
        assert len(tasks) == settings.BRIEFING_MAX_OPEN_TASKS
        assert not_shown == 12


class TestLoadGoalActivity:
    @pytest.mark.asyncio
    async def test_no_goals_no_query(self):
        db = MagicMock()
        db.execute = AsyncMock()
        assert await inputs._load_goal_activity(db, uuid7(), [], datetime.now(UTC)) == []
        db.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_counts_and_days_since_newest_activity(self):
        now = datetime(2026, 10, 7, 6, 0, tzinfo=UTC)
        active, stalled = uuid7(), uuid7()
        goals = [
            {"id": active, "title": "Launch ClientPal", "horizon": "short_term",
             "created_at": now - timedelta(days=40), "updated_at": None},
            {"id": stalled, "title": "Run a marathon", "horizon": "long_term",
             "created_at": now - timedelta(days=60), "updated_at": now - timedelta(days=23)},
        ]  # fmt: skip
        grouped = [
            {"goal_id": active, "done_recent": 2, "open_count": 3, "last_task_activity": now - timedelta(days=1)}
        ]
        db = MagicMock()
        db.execute = AsyncMock(return_value=_result(grouped))
        activity = await inputs._load_goal_activity(db, uuid7(), goals, now)

        sql = _sql(db.execute.call_args.args[0])
        assert "GROUP BY tasks.goal_id" in sql and "tasks.is_deleted IS false" in sql
        assert activity[0] == {
            "id": active,
            "title": "Launch ClientPal",
            "horizon": "short_term",
            "done_recent": 2,
            "open_count": 3,
            "days_since_activity": 1,
        }
        assert activity[1]["done_recent"] == 0 and activity[1]["open_count"] == 0
        assert activity[1]["days_since_activity"] == 23  # the goal's own update, no tasks


class TestGatherBriefingInputs:
    @pytest.mark.asyncio
    async def test_ends_its_read_transaction_and_uses_open_goals_only(self):
        db = MagicMock()
        db.commit = AsyncMock()
        user = {"id": uuid7(), "timezone": "Africa/Lagos", "last_briefing_sent_at": None}
        with (
            patch(f"{MODULE}._load_change_records", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}._load_changed_items", new=AsyncMock(return_value=([], []))),
            patch(f"{MODULE}._load_todays_calendar", new=AsyncMock(return_value=("failed", []))),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])) as mock_goals,
            patch(f"{MODULE}._load_open_tasks", new=AsyncMock(return_value=([], 0))),
            patch(f"{MODULE}._load_goal_activity", new=AsyncMock(return_value=[])),
        ):
            result = await inputs.gather_briefing_inputs(db, user, datetime.now(UTC))
        db.commit.assert_awaited_once()
        mock_goals.assert_awaited_once()
        assert result.calendar_status == "failed"
        assert result.local_now.tzinfo == LAGOS
        assert inputs.is_empty_day(result) is True

    def test_is_empty_day_false_with_any_open_task(self):
        empty = inputs.BriefingInputs(
            local_now=datetime.now(UTC), changes_since=datetime.now(UTC), change_records=[], tasks_created=[],
            tasks_done=[], goals_created=[], goals_done=[], calendar_status="ok", calendar=[],
            open_tasks=[{"title": "x"}], open_tasks_not_shown=0, goal_activity=[],
        )  # fmt: skip
        assert inputs.is_empty_day(empty) is False
