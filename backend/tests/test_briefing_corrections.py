"""Unit tests for the briefing-corrections store/retrieve (Feature 1.10.11 §2b): the newest
non-invalidated corrections are loaded (bounded, newest-first, invalidated excluded via an
`invalidated_at IS NULL` filter), and a captured correction is written."""

from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.briefing.corrections import (
    capture_briefing_correction,
    load_briefing_corrections,
    record_briefing_correction,
)
from src.app.core.config import settings

MODULE = "src.app.core.briefing.corrections"


class TestLoadBriefingCorrections:
    @pytest.mark.asyncio
    async def test_loads_newest_non_invalidated_bounded(self, mock_db):
        rows = [{"text": "deadlines first"}, {"text": "stop surfacing standups"}]
        with patch(f"{MODULE}.crud_briefing_corrections") as mock_crud:
            mock_crud.get_multi = AsyncMock(return_value={"data": rows})
            out = await load_briefing_corrections(mock_db, uuid7())

        assert out == ["deadlines first", "stop surfacing standups"]
        kwargs = mock_crud.get_multi.await_args.kwargs
        assert kwargs["invalidated_at"] is None  # IS NULL → only live corrections
        assert kwargs["sort_columns"] == "created_at" and kwargs["sort_orders"] == "desc"
        assert kwargs["limit"] == settings.BRIEFING_CORRECTIONS_LIMIT

    @pytest.mark.asyncio
    async def test_none_returns_empty(self, mock_db):
        with patch(f"{MODULE}.crud_briefing_corrections") as mock_crud:
            mock_crud.get_multi = AsyncMock(return_value={"data": []})
            assert await load_briefing_corrections(mock_db, uuid7()) == []


class TestRecordBriefingCorrection:
    @pytest.mark.asyncio
    async def test_creates_a_row_with_the_text(self, mock_db):
        user_id = uuid7()
        with patch(f"{MODULE}.crud_briefing_corrections") as mock_crud:
            mock_crud.create = AsyncMock(return_value={"id": uuid7()})
            with patch(f"{MODULE}.crud_ai_decision_logs.create", new=AsyncMock()) as log:
                await record_briefing_correction(mock_db, user_id, "lead with revenue")

        assert "lead with revenue" not in str(log.await_args.kwargs["object"])  # ids only
        obj = mock_crud.create.await_args.kwargs["object"]
        assert obj.user_id == user_id and obj.text == "lead with revenue"


class TestCaptureBriefingCorrection:
    @pytest.mark.asyncio
    async def test_a_classified_correction_is_recorded(self, mock_db):
        user_id = uuid7()
        with (
            patch(f"{MODULE}.classify_briefing_correction", new=AsyncMock(return_value="lead with deadlines")),
            patch(f"{MODULE}.crud_briefing_corrections") as mock_crud,
        ):
            mock_crud.create = AsyncMock(return_value={"id": uuid7()})
            with patch(f"{MODULE}.crud_ai_decision_logs.create", new=AsyncMock()):
                saved = await capture_briefing_correction(mock_db, user_id, "ugh, deadlines first")

        assert saved == "lead with deadlines"

        assert mock_crud.create.await_args.kwargs["object"].text == "lead with deadlines"

    @pytest.mark.asyncio
    async def test_a_non_correction_records_nothing(self, mock_db):
        with (
            patch(f"{MODULE}.classify_briefing_correction", new=AsyncMock(return_value=None)),
            patch(f"{MODULE}.crud_briefing_corrections") as mock_crud,
        ):
            mock_crud.create = AsyncMock()
            await capture_briefing_correction(mock_db, uuid7(), "I'll do the gym first")
        mock_crud.create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_classify_failure_is_swallowed(self, mock_db):
        with (
            patch(f"{MODULE}.classify_briefing_correction", new=AsyncMock(side_effect=RuntimeError("boom"))),
            patch(f"{MODULE}.crud_briefing_corrections") as mock_crud,
        ):
            mock_crud.create = AsyncMock()
            await capture_briefing_correction(mock_db, uuid7(), "whatever")  # must not raise
        mock_crud.create.assert_not_awaited()
