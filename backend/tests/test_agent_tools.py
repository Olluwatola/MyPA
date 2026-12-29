"""Unit tests for core/llm/agent_tools.py: each read-tool handler wraps existing CRUD/core,
scopes to the user, formats a plain-text observation, and returns a "nothing found" string
rather than raising on an empty result."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from uuid6 import uuid7

from src.app.core.llm import agent_tools
from src.app.core.llm.agent import ToolActionFailed
from src.app.core.llm.agent_tools import (
    _complete_task,
    _create_goal,
    _create_task,
    _get_item_origin,
    _link_task_to_goal,
    _list_goals,
    _match_rules,
    _read_calendar,
    _remove_briefing_rule,
    _search_memory,
    _search_tasks,
    _simulate_schedule,
    _update_goal_status,
)

MODULE = "src.app.core.llm.agent_tools"


class TestSearchTasks:
    @pytest.mark.asyncio
    async def test_lists_open_tasks_and_filters_by_query(self, mock_db):
        rows = [
            {"title": "Buy groceries", "description": None, "status": "open", "urgency": "medium", "due_date": None},
            {
                "title": "Call dentist",
                "description": "about the filling",
                "status": "open",
                "urgency": "high",
                "due_date": date(2026, 12, 1),
            },
        ]
        with patch(f"{MODULE}.crud_tasks.get_multi", new=AsyncMock(return_value={"data": rows})) as get_multi:
            out = await _search_tasks(mock_db, uuid4(), {"query": "dentist"})

        assert "Call dentist" in out
        assert "Buy groceries" not in out
        assert "due 2026-12-01" in out
        assert get_multi.call_args.kwargs["status"] == "open"

    @pytest.mark.asyncio
    async def test_status_all_drops_the_status_filter(self, mock_db):
        with patch(f"{MODULE}.crud_tasks.get_multi", new=AsyncMock(return_value={"data": []})) as get_multi:
            out = await _search_tasks(mock_db, uuid4(), {"status": "all"})

        assert out == "No matching tasks."
        assert "status" not in get_multi.call_args.kwargs


class TestListGoals:
    @pytest.mark.asyncio
    async def test_formats_open_goals(self, mock_db):
        goals = [{"title": "Launch ClientPal", "horizon": "short_term"}]
        with patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=goals)):
            out = await _list_goals(mock_db, uuid4(), {})
        assert "Launch ClientPal" in out

    @pytest.mark.asyncio
    async def test_no_goals(self, mock_db):
        with patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])):
            out = await _list_goals(mock_db, uuid4(), {})
        assert out == "No open goals."


class TestSearchMemory:
    @pytest.mark.asyncio
    async def test_returns_summaries(self, mock_db):
        records = [SimpleNamespace(summary="Prefers mornings"), SimpleNamespace(summary="Based in Lagos")]
        with patch(f"{MODULE}.search_similar_memories", new=AsyncMock(return_value=records)):
            out = await _search_memory(mock_db, uuid4(), {"query": "schedule"})
        assert "Prefers mornings" in out and "Based in Lagos" in out

    @pytest.mark.asyncio
    async def test_empty_query_short_circuits(self, mock_db):
        with patch(f"{MODULE}.search_similar_memories", new=AsyncMock()) as search:
            out = await _search_memory(mock_db, uuid4(), {})
        assert out == "Provide a query to search memory."
        search.assert_not_awaited()


@pytest.fixture(autouse=True)
def utc_user():
    with patch("src.app.crud.crud_users.crud_users.get", new=AsyncMock(return_value={"timezone": "UTC"})):
        yield


class TestReadCalendar:
    @pytest.mark.asyncio
    async def test_no_connection(self, mock_db):
        with patch(f"{MODULE}.crud_integration_connections.get", new=AsyncMock(return_value=None)):
            out = await _read_calendar(mock_db, uuid4(), {})
        assert out == "No calendar is connected."

    @pytest.mark.asyncio
    async def test_lists_events_in_window(self, mock_db):
        with (
            patch(f"{MODULE}.crud_integration_connections.get", new=AsyncMock(return_value={"id": uuid4()})),
            patch(f"{MODULE}.get_valid_access_token", new=AsyncMock(return_value="tok")),
            patch(f"{MODULE}.calendar_list_events", new=AsyncMock(return_value=[{"summary": "Standup"}])),
            patch(f"{MODULE}.parse_calendar_event", return_value="Standup at 9am"),
            patch(f"{MODULE}.crud_users.get", new=AsyncMock(return_value=None)),
        ):
            out = await _read_calendar(mock_db, uuid4(), {"start": "2026-12-01", "end": "2026-12-02"})
        assert out == "- Standup at 9am"


class TestSimulateSchedule:
    @pytest.mark.asyncio
    async def test_free_slot(self, mock_db):
        with (
            patch(f"{MODULE}.crud_integration_connections.get", new=AsyncMock(return_value={"id": uuid4()})),
            patch(f"{MODULE}.get_valid_access_token", new=AsyncMock(return_value="tok")),
            patch(f"{MODULE}.calendar_list_events", new=AsyncMock(return_value=[])),
        ):
            out = await _simulate_schedule(mock_db, uuid4(), {"start": "2026-12-01T15:00:00+00:00"})
        assert "is free" in out

    @pytest.mark.asyncio
    async def test_conflicting_slot(self, mock_db):
        with (
            patch(f"{MODULE}.crud_integration_connections.get", new=AsyncMock(return_value={"id": uuid4()})),
            patch(f"{MODULE}.get_valid_access_token", new=AsyncMock(return_value="tok")),
            patch(f"{MODULE}.calendar_list_events", new=AsyncMock(return_value=[{"summary": "Standup"}])),
            patch(f"{MODULE}.parse_calendar_event", return_value="Standup at 3pm"),
        ):
            out = await _simulate_schedule(mock_db, uuid4(), {"start": "2026-12-01T15:00:00+00:00"})
        assert "conflicts with: Standup at 3pm" in out

    @pytest.mark.asyncio
    async def test_no_calendar_still_lets_the_agent_suggest(self, mock_db):
        with patch(f"{MODULE}.crud_integration_connections.get", new=AsyncMock(return_value=None)):
            out = await _simulate_schedule(mock_db, uuid4(), {"start": "2026-12-01T15:00:00+00:00"})
        assert "No calendar is connected" in out


class TestCreateTask:
    @pytest.mark.asyncio
    async def test_creates_with_conversation_source(self, mock_db):
        with patch(f"{MODULE}.crud_tasks.create", new=AsyncMock(return_value={"title": "Buy milk"})) as create:
            out = await _create_task(mock_db, uuid4(), {"title": "Buy milk", "due_date": "2026-12-05"})
        assert "Buy milk" in out
        obj = create.call_args.kwargs["object"]
        assert obj.source == "conversation"
        assert obj.due_date == date(2026, 12, 5)

    @pytest.mark.asyncio
    async def test_missing_title_raises(self, mock_db):
        with patch(f"{MODULE}.crud_tasks.create", new=AsyncMock()) as create:
            with pytest.raises(ToolActionFailed, match="needs a title"):
                await _create_task(mock_db, uuid4(), {})
        create.assert_not_awaited()


class TestCompleteTask:
    @pytest.mark.asyncio
    async def test_unique_match_is_completed_and_synced(self, mock_db):
        task_id = uuid4()
        rows = {"data": [{"id": task_id, "title": "Buy milk"}]}
        with (
            patch(f"{MODULE}.crud_tasks.get_multi", new=AsyncMock(return_value=rows)),
            patch(f"{MODULE}.crud_tasks.update", new=AsyncMock()) as update,
            patch(f"{MODULE}._enqueue_status_sync", new=AsyncMock()) as sync,
        ):
            out = await _complete_task(mock_db, uuid4(), {"query": "milk"})
        assert out == "Marked “Buy milk” done."
        assert update.call_args.kwargs["object"] == {"status": "done"}
        sync.assert_awaited_once_with("task", task_id)

    @pytest.mark.asyncio
    async def test_ambiguous_match_raises_without_updating(self, mock_db):
        rows = {"data": [{"id": uuid4(), "title": "Call Sam"}, {"id": uuid4(), "title": "Call Pat"}]}
        with (
            patch(f"{MODULE}.crud_tasks.get_multi", new=AsyncMock(return_value=rows)),
            patch(f"{MODULE}.crud_tasks.update", new=AsyncMock()) as update,
        ):
            with pytest.raises(ToolActionFailed, match="Several open tasks match"):
                await _complete_task(mock_db, uuid4(), {"query": "call"})
        update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_match_raises(self, mock_db):
        with patch(f"{MODULE}.crud_tasks.get_multi", new=AsyncMock(return_value={"data": []})):
            with pytest.raises(ToolActionFailed, match="No open task matches"):
                await _complete_task(mock_db, uuid4(), {"query": "nope"})


class TestCreateGoal:
    @pytest.mark.asyncio
    async def test_creates_goal(self, mock_db):
        with patch(f"{MODULE}.crud_goals.create", new=AsyncMock(return_value={"title": "Learn Rust"})) as create:
            out = await _create_goal(mock_db, uuid4(), {"title": "Learn Rust", "horizon": "long_term"})
        assert "Learn Rust" in out
        assert create.call_args.kwargs["object"].horizon == "long_term"


class TestUpdateGoalStatus:
    @pytest.mark.asyncio
    async def test_sets_status_and_syncs(self, mock_db):
        goal_id = uuid4()
        with (
            patch(
                f"{MODULE}.crud_goals.get_multi",
                new=AsyncMock(return_value={"data": [{"id": goal_id, "title": "Ship v1"}]}),
            ),  # noqa: E501
            patch(f"{MODULE}.crud_goals.update", new=AsyncMock()) as update,
            patch(f"{MODULE}._enqueue_status_sync", new=AsyncMock()) as sync,
        ):
            out = await _update_goal_status(mock_db, uuid4(), {"query": "ship", "status": "done"})
        assert out == "Set goal “Ship v1” to done."
        assert update.call_args.kwargs["object"] == {"status": "done"}
        sync.assert_awaited_once_with("goal", goal_id)

    @pytest.mark.asyncio
    async def test_rejects_unknown_status(self, mock_db):
        with patch(f"{MODULE}.crud_goals.get_multi", new=AsyncMock()) as get_multi:
            with pytest.raises(ToolActionFailed, match="Status must be one of"):
                await _update_goal_status(mock_db, uuid4(), {"query": "ship", "status": "archived"})
        get_multi.assert_not_awaited()


class TestLinkTaskToGoal:
    @pytest.mark.asyncio
    async def test_links_unique_task_and_goal(self, mock_db):
        task_id, goal_id = uuid4(), uuid4()
        tasks = {"data": [{"id": task_id, "title": "Write tests"}]}
        goals = {"data": [{"id": goal_id, "title": "Ship v1"}]}
        with (
            patch(f"{MODULE}.crud_tasks.get_multi", new=AsyncMock(return_value=tasks)),
            patch(f"{MODULE}.crud_goals.get_multi", new=AsyncMock(return_value=goals)),
            patch(f"{MODULE}.crud_tasks.update", new=AsyncMock()) as update,
        ):
            out = await _link_task_to_goal(mock_db, uuid4(), {"task_query": "tests", "goal_query": "ship"})
        assert out == "Linked “Write tests” to goal “Ship v1”."
        assert update.call_args.kwargs["object"] == {"goal_id": goal_id, "goal_id_manually_set": True}


class TestItemOrigin:
    """Feature 1.17 slice 3: the agent can say where a task or goal came from."""

    @staticmethod
    def _task(**over):
        row = {
            "id": uuid4(),
            "title": "Fix Netflix account",
            "description": None,
            "status": "open",
            "urgency": "medium",
            "due_date": None,
            "source": "email",
            "memory_record_id": None,
            "origin": {
                "kind": "email",
                "ref": "m1",
                "label": "Your Netflix sign-in",
                "occurred_at": "2026-12-02T08:00:00Z",
                "url": "https://mail.google.com/mail/u/0/#all/t1",
                "excerpt": "update your payment",
            },
        }
        return row | over

    @pytest.mark.asyncio
    async def test_search_tasks_shows_the_source(self, mock_db):
        rows = [self._task(), self._task(title="Buy milk", source="manual", origin=None)]
        with patch(f"{MODULE}.crud_tasks.get_multi", new=AsyncMock(return_value={"data": rows})):
            out = await _search_tasks(mock_db, uuid4(), {})
        assert "- Fix Netflix account [open, urgency medium] — from email “Your Netflix sign-in” (Dec 2)" in out
        assert "- Buy milk [open, urgency medium]" in out.splitlines()

    @pytest.mark.asyncio
    async def test_list_goals_shows_the_source(self, mock_db):
        goals = [{"title": "Save money", "horizon": None, "source": "conversation", "origin": {"kind": "chat_agent"}}]
        with patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=goals)):
            out = await _list_goals(mock_db, uuid4(), {})
        assert out == "- Save money — from conversation"

    @staticmethod
    def _patches(rows, record=None):
        return (
            patch(f"{MODULE}.crud_tasks.get_multi", new=AsyncMock(return_value={"data": rows})),
            patch(f"{MODULE}.crud_ai_access_audits.create", new=AsyncMock()),
            patch(f"{MODULE}.crud_memory_extraction_records.get", new=AsyncMock(return_value=record)),
        )

    @pytest.mark.asyncio
    async def test_traces_an_email_task_and_audits_the_read(self, mock_db):
        user_id, task = uuid4(), self._task(memory_record_id=uuid4())
        p = self._patches([task], record={"summary": "Netflix asked to update payment details."})
        with p[0] as get_multi, p[1] as audit, p[2] as get_record:
            out = await _get_item_origin(mock_db, user_id, {"item_type": "task", "name": "netflix"})
        assert "source: email" in out and "From: Your Netflix sign-in" in out
        assert "Link: https://mail.google.com/mail/u/0/#all/t1" in out and "“update your payment”" in out
        assert "Netflix asked to update payment details." in out
        assert get_multi.call_args.kwargs["user_id"] == user_id  # scoped to the user
        assert get_record.call_args.kwargs["user_id"] == user_id
        row = audit.call_args.kwargs["object"]
        assert (row.user_id, row.source_type, row.source_id) == (user_id, "task", task["id"])
        assert row.purpose == "agent traced item origin"

    @pytest.mark.asyncio
    async def test_an_old_task_says_no_source_recorded(self, mock_db):
        p = self._patches([self._task(origin=None)])
        with p[0], p[1], p[2]:
            out = await _get_item_origin(mock_db, uuid4(), {"item_type": "task", "name": "netflix"})
        assert "No source recorded" in out

    @pytest.mark.asyncio
    async def test_a_manual_task_says_the_user_added_it(self, mock_db):
        p = self._patches([self._task(source="manual", origin=None)])
        with p[0], p[1], p[2]:
            out = await _get_item_origin(mock_db, uuid4(), {"item_type": "task", "name": "netflix"})
        assert "added it themselves" in out

    @pytest.mark.asyncio
    async def test_a_goal_is_traced_from_live_goals(self, mock_db):
        goal = {
            "id": uuid4(),
            "title": "Save money",
            "source": "notion",
            "memory_record_id": None,
            "origin": {"kind": "notion", "ref": "blk-1", "url": "https://www.notion.so/p#b"},
        }
        with (
            patch(f"{MODULE}.crud_goals.get_multi", new=AsyncMock(return_value={"data": [goal]})),
            patch(f"{MODULE}.crud_ai_access_audits.create", new=AsyncMock()) as audit,
        ):
            out = await _get_item_origin(mock_db, uuid4(), {"item_type": "goal", "name": "save"})
        assert "Kind: notion" in out and "Quote" not in out
        assert audit.call_args.kwargs["object"].source_type == "goal"

    @pytest.mark.asyncio
    async def test_bad_arguments_raise(self, mock_db):
        with pytest.raises(ToolActionFailed):
            await _get_item_origin(mock_db, uuid4(), {"item_type": "event", "name": "x"})


class TestSearchTasksDue:
    @pytest.mark.asyncio
    async def test_overdue_is_filtered_in_sql_before_the_limit(self, mock_db):
        with (
            patch(f"{MODULE}.crud_tasks.get_multi", new=AsyncMock(return_value={"data": []})) as get_multi,
            patch(f"{MODULE}._user_zone", new=AsyncMock(return_value=UTC)),
        ):
            await _search_tasks(mock_db, uuid4(), {"due": "overdue"})

        assert get_multi.call_args.kwargs["due_date__lt"] == datetime.now(UTC).date()
        assert get_multi.call_args.kwargs["sort_columns"] == "due_date"


class TestRemoveBriefingRule:
    @pytest.mark.asyncio
    async def test_forget_that_rule_binds_the_newest_and_invalidates_only_it(self, mock_db):
        rules = [{"id": uuid4(), "text": "lead with deadlines"}, {"id": uuid4(), "text": "no standups"}]
        with patch(f"{MODULE}.crud_briefing_corrections") as crud, patch(f"{MODULE}.log_rule_change", new=AsyncMock()):
            crud.get_multi = AsyncMock(return_value={"data": rules})
            crud.update = AsyncMock()
            prepared = await _match_rules(mock_db, uuid4(), {})
            await _remove_briefing_rule(mock_db, uuid4(), {"ids": prepared.ids})

        assert prepared.ids == [str(rules[0]["id"])]
        crud.update.assert_awaited_once()


class TestUpdateTask:
    @pytest.mark.asyncio
    async def test_a_change_sets_the_manual_edit_flags(self, mock_db):
        task = {"id": uuid7(), "title": "Go to gym"}
        with (
            patch.object(agent_tools, "_open_tasks", new=AsyncMock(return_value=[task])),
            patch.object(agent_tools.crud_tasks, "update", new=AsyncMock()) as update,
        ):
            args = {"query": "gym", "due_date": "2027-01-01", "urgency": "high"}
            await agent_tools._update_task(mock_db, uuid7(), args)

        assert update.await_args.kwargs["object"] == {
            "due_date": date(2027, 1, 1), "urgency": "high", "urgency_manually_set": True,
        }

    @pytest.mark.asyncio
    async def test_a_bad_date_changes_nothing(self, mock_db):
        with pytest.raises(ToolActionFailed):
            await agent_tools._update_task(mock_db, uuid7(), {"query": "gym", "due_date": "Friday"})

    def test_only_task_and_goal_writes_offer_always(self):
        always = {t.definition.name for t in agent_tools.AGENT_TOOLS if t.writes and t.always_allowed}
        assert always == {
            "create_task", "update_task", "complete_task", "create_goal", "update_goal_status", "link_task_to_goal",
        }
