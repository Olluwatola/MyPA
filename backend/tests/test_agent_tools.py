"""Unit tests for core/llm/agent_tools.py: each read-tool handler wraps existing CRUD/core,
scopes to the user, formats a plain-text observation, and returns a "nothing found" string
rather than raising on an empty result."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.app.core.llm.agent_tools import _list_goals, _read_calendar, _search_memory, _search_tasks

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
