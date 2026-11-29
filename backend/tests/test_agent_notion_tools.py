"""Unit tests for core/llm/agent_notion_tools.py — the Notion clarification tools (fold #6). Each
is scoped to the user's oldest pending clarification block, reads/writes via the existing Notion
code, and raises ToolActionFailed when it can't act."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.app.core.llm.agent import ToolActionFailed
from src.app.core.llm.agent_notion_tools import _link_notion_block_to_goal, _read_notion_clarification

MODULE = "src.app.core.llm.agent_notion_tools"


class TestReadNotionClarification:
    @pytest.mark.asyncio
    async def test_reads_the_block_and_its_page_with_a_link(self, mock_db):
        pending = {"id": uuid4(), "notion_block_id": "b1", "notion_page_id": "p1"}
        block = SimpleNamespace(plain_text="Buy flowers for the launch")
        page = [SimpleNamespace(plain_text="Launch plan"), SimpleNamespace(plain_text="Buy flowers for the launch")]
        with (
            patch(f"{MODULE}.get_oldest_pending_clarification", new=AsyncMock(return_value=pending)),
            patch(f"{MODULE}.crud_notion_connection.get", new=AsyncMock(return_value={"access_token": "enc"})),
            patch(f"{MODULE}.decrypt_token", return_value="tok"),
            patch(f"{MODULE}.get_block", new=AsyncMock(return_value=block)),
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=page)),
        ):
            out = await _read_notion_clarification(mock_db, uuid4(), {})
        assert "Buy flowers for the launch" in out
        assert "Launch plan" in out
        assert "notion.so" in out

    @pytest.mark.asyncio
    async def test_no_pending_block_raises(self, mock_db):
        with patch(f"{MODULE}.get_oldest_pending_clarification", new=AsyncMock(return_value=None)):
            with pytest.raises(ToolActionFailed, match="no Notion block waiting"):
                await _read_notion_clarification(mock_db, uuid4(), {})

    @pytest.mark.asyncio
    async def test_notion_not_connected_raises(self, mock_db):
        pending = {"id": uuid4(), "notion_block_id": "b1", "notion_page_id": "p1"}
        with (
            patch(f"{MODULE}.get_oldest_pending_clarification", new=AsyncMock(return_value=pending)),
            patch(f"{MODULE}.crud_notion_connection.get", new=AsyncMock(return_value=None)),
        ):
            with pytest.raises(ToolActionFailed, match="Notion isn't connected"):
                await _read_notion_clarification(mock_db, uuid4(), {})


class TestLinkNotionBlockToGoal:
    @pytest.mark.asyncio
    async def test_links_the_block_and_clears_the_flag(self, mock_db):
        sync_id, goal_id = uuid4(), uuid4()
        pending = {"id": sync_id, "notion_block_id": "b1", "notion_page_id": "p1"}
        with (
            patch(f"{MODULE}.get_oldest_pending_clarification", new=AsyncMock(return_value=pending)),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[{"id": goal_id, "title": "Redesign"}])),
            patch(f"{MODULE}.persist_notion_block_outcome", new=AsyncMock()) as persist,
            patch(f"{MODULE}.crud_notion_block_sync.update", new=AsyncMock()) as update,
        ):
            out = await _link_notion_block_to_goal(mock_db, uuid4(), {"goal_query": "redesign"})
        assert "Redesign" in out
        action = persist.call_args.args[5][0]
        assert action.kind == "link" and action.item_type == "goal" and action.item_id == goal_id
        # the clarification is marked resolved
        assert update.call_args.kwargs["object"] == {"clarification_requested_at": None}
        assert update.call_args.kwargs["id"] == sync_id

    @pytest.mark.asyncio
    async def test_empty_query_raises(self, mock_db):
        with pytest.raises(ToolActionFailed):
            await _link_notion_block_to_goal(mock_db, uuid4(), {})

    @pytest.mark.asyncio
    async def test_unknown_goal_raises(self, mock_db):
        pending = {"id": uuid4(), "notion_block_id": "b1", "notion_page_id": "p1"}
        with (
            patch(f"{MODULE}.get_oldest_pending_clarification", new=AsyncMock(return_value=pending)),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.persist_notion_block_outcome", new=AsyncMock()) as persist,
        ):
            with pytest.raises(ToolActionFailed, match="No open goal matches"):
                await _link_notion_block_to_goal(mock_db, uuid4(), {"goal_query": "nope"})
        persist.assert_not_awaited()
