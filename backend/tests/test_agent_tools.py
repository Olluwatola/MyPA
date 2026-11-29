"""Unit tests for core/llm/agent_tools.py: each read-tool handler wraps existing CRUD/core,
scopes to the user, formats a plain-text observation, and returns a "nothing found" string
rather than raising on an empty result."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.app.core.llm.agent import ToolActionFailed
from src.app.core.llm.agent_tools import (
    _complete_task,
    _create_goal,
    _create_task,
    _link_task_to_goal,
    _list_goals,
    _read_calendar,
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
            {"title": "Call dentist", "description": "about the filling", "status": "open", "urgency": "high",
             "due_date": date(2026, 12, 1)},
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
            patch(f"{MODULE}.crud_goals.get_multi", new=AsyncMock(return_value={"data": [{"id": goal_id, "title": "Ship v1"}]})),  # noqa: E501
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
