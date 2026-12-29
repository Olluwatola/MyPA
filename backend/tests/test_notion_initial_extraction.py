"""Unit tests for the new-page orchestrator (Feature 1.10.10 — engine #5 folded into #4): a new
page is classified per block with `classify_fresh_block` (items-only, no clarification), a cheap
pre-filter skips non-actionable block types before the high-tier call, and every block — classified,
or skipped — gets a watermark; an errored one does not, so a later check retries it."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.notion.client import NotionBlock
from src.app.core.notion.initial_extraction import run_initial_extraction
from src.app.core.privacy.redact import Redactor
from src.app.schemas.notion_classification import NotionExtractedItem, NotionFreshClassificationResult

MODULE = "src.app.core.notion.initial_extraction"


def _block(block_id: str, text: str = "some text", block_type: str = "paragraph") -> NotionBlock:
    return NotionBlock(
        id=block_id,
        type=block_type,
        plain_text=text,
        last_edited_time=datetime.now(UTC),
        has_children=False,
        parent={"type": "page_id", "page_id": "page-1"},
        raw={},
    )


def _actionable(title: str, **kw) -> NotionFreshClassificationResult:
    item = NotionExtractedItem(item_type="task", title=title, confidence=0.9, **kw)
    return NotionFreshClassificationResult(outcome="actionable", summary=title, items=[item])


@pytest.fixture(autouse=True)
def _patches():
    """load_open_goals empty by default; clamp_item passes text through (no LLM in unit tests); the
    audit writes are stubbed so they don't hit the mock DB (asserted in TestNewPageAudit)."""
    with (
        patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])) as mock_load,
        patch(f"{MODULE}.masked_page_context", new=AsyncMock(return_value=(Redactor(), "page"))),
        patch(f"{MODULE}.record_notion_page_access", new=AsyncMock()),
        patch(f"{MODULE}.record_notion_classification_decision", new=AsyncMock()),
    ):
        yield mock_load


def _sync_mock():
    mock_sync = AsyncMock()
    mock_sync.get = AsyncMock(return_value=None)
    mock_sync.create = AsyncMock(return_value=SimpleNamespace(id=uuid7()))
    mock_sync.update = AsyncMock()
    return mock_sync


class TestNewPageFold:
    @pytest.mark.asyncio
    async def test_classifies_each_actionable_block_and_persists_items(self, mock_db):
        blocks = [_block("b1", "finish the deck"), _block("b2", "call the client")]
        with (
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=blocks)),
            patch(
                f"{MODULE}.classify_fresh_block",
                new=AsyncMock(side_effect=[_actionable("Finish deck"), _actionable("Call client")]),
            ) as mock_classify,
            patch(f"{MODULE}.persist_notion_block_outcome", new=AsyncMock()) as mock_persist,
            patch(f"{MODULE}.crud_notion_block_sync", new=_sync_mock()) as mock_sync,
        ):
            await run_initial_extraction(mock_db, uuid7(), "token", "page-1")

        assert mock_classify.await_count == 2
        assert mock_persist.await_count == 2
        # One item created per block, and every block watermarked.
        assert len(mock_persist.call_args_list[0].args[5]) == 1
        assert mock_sync.create.await_count == 2

    @pytest.mark.asyncio
    async def test_non_actionable_block_types_are_skipped_but_watermarked(self, mock_db):
        blocks = [
            _block("para", "do the thing"),
            _block("div", "", block_type="divider"),
            _block("head", "Section title", block_type="heading_1"),
            _block("empty", "   "),  # whitespace-only
        ]
        with (
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=blocks)),
            patch(
                f"{MODULE}.classify_fresh_block", new=AsyncMock(return_value=_actionable("Do the thing"))
            ) as mock_classify,
            patch(f"{MODULE}.persist_notion_block_outcome", new=AsyncMock()),
            patch(f"{MODULE}.crud_notion_block_sync", new=_sync_mock()) as mock_sync,
        ):
            await run_initial_extraction(mock_db, uuid7(), "token", "page-1")

        # Only the real paragraph is classified; all four blocks still get a watermark.
        mock_classify.assert_awaited_once()
        assert mock_sync.create.await_count == 4

    @pytest.mark.asyncio
    async def test_insufficient_context_on_new_page_creates_nothing_and_never_escalates(self, mock_db):
        blocks = [_block("b1", "the project")]
        result = NotionFreshClassificationResult(outcome="insufficient_context", summary="the project", items=[])
        with (
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=blocks)),
            patch(f"{MODULE}.classify_fresh_block", new=AsyncMock(return_value=result)),
            patch(f"{MODULE}.persist_notion_block_outcome", new=AsyncMock()) as mock_persist,
            patch(f"{MODULE}.crud_notion_block_sync", new=_sync_mock()),
        ):
            await run_initial_extraction(mock_db, uuid7(), "token", "page-1")

        # Persisted with NO actions (items-only treats insufficient_context as not-actionable);
        # there is no clarification path imported here at all.
        mock_persist.assert_awaited_once()
        assert mock_persist.call_args.args[5] == []

    @pytest.mark.asyncio
    async def test_one_failed_classification_does_not_abort_rest_and_failed_block_is_left_unmarked(self, mock_db):
        blocks = [_block("b1", "task one"), _block("b2", "task two")]
        with (
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=blocks)),
            patch(
                f"{MODULE}.classify_fresh_block",
                new=AsyncMock(side_effect=[RuntimeError("boom"), _actionable("Task two")]),
            ),
            patch(f"{MODULE}.persist_notion_block_outcome", new=AsyncMock()) as mock_persist,
            patch(f"{MODULE}.crud_notion_block_sync", new=_sync_mock()) as mock_sync,
        ):
            await run_initial_extraction(mock_db, uuid7(), "token", "page-1")

        # Only the good block persists and is watermarked; the failed one is retried later.
        mock_persist.assert_awaited_once()
        assert mock_sync.create.await_count == 1

    @pytest.mark.asyncio
    async def test_empty_page_returns_early(self, mock_db):
        with (
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.classify_fresh_block", new=AsyncMock()) as mock_classify,
            patch(f"{MODULE}.crud_notion_block_sync", new=_sync_mock()),
        ):
            await run_initial_extraction(mock_db, uuid7(), "token", "page-1")
        mock_classify.assert_not_awaited()


class TestNewPageGoalLink:
    @pytest.mark.asyncio
    async def test_open_goals_loaded_once_and_confident_link_kept(self, mock_db):
        goal_id = uuid7()
        open_goals = [{"id": goal_id, "title": "Launch ClientPal", "description": None, "horizon": None}]
        blocks = [_block("b1", "draft the landing page")]
        result = _actionable("Draft landing page", goal_ref=1, goal_link_confidence=0.9)

        with (
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=open_goals)) as mock_load,
            patch(f"{MODULE}.masked_page_context", new=AsyncMock(return_value=(Redactor(), "page"))),
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=blocks)),
            patch(f"{MODULE}.classify_fresh_block", new=AsyncMock(return_value=result)) as mock_classify,
            patch(f"{MODULE}.persist_notion_block_outcome", new=AsyncMock()) as mock_persist,
            patch(f"{MODULE}.crud_notion_block_sync", new=_sync_mock()),
        ):
            await run_initial_extraction(mock_db, uuid7(), "token", "page-1")

        mock_load.assert_awaited_once()
        assert mock_classify.call_args.args[3] == open_goals  # (user_id, page_context, block, goals)
        assert mock_persist.call_args.args[5][0].goal_id == goal_id


class TestNewPageAudit:
    """1.10.10 §5: a new-page run leaves one access-audit row for the page read, and one
    decision-log row per classified block (mode=new_page)."""

    @pytest.mark.asyncio
    async def test_records_page_access_once_and_a_decision_per_classified_block(self, mock_db):
        blocks = [_block("b1", "finish the deck"), _block("div", "", block_type="divider")]
        with (
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=blocks)),
            patch(f"{MODULE}.classify_fresh_block", new=AsyncMock(return_value=_actionable("Finish deck"))),
            patch(f"{MODULE}.persist_notion_block_outcome", new=AsyncMock()),
            patch(f"{MODULE}.crud_notion_block_sync", new=_sync_mock()),
            patch(f"{MODULE}.record_notion_page_access", new=AsyncMock()) as mock_access,
            patch(f"{MODULE}.record_notion_classification_decision", new=AsyncMock()) as mock_decision,
        ):
            await run_initial_extraction(mock_db, uuid7(), "token", "page-1")

        mock_access.assert_awaited_once()  # one row per page read, not per block
        # Only the real block is classified (the divider is pre-filtered) -> one decision row.
        mock_decision.assert_awaited_once()
        assert mock_decision.await_args.kwargs["mode"] == "new_page"
        assert mock_decision.await_args.kwargs["items_created"] == 1
