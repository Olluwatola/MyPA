"""Unit tests for core/llm/context.py: the token-budget tail, incremental summarize-the-middle
(with the seq watermark), oversized-item clamping, preference loading, and the preamble."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.app.core.llm import context
from src.app.core.llm.context import (
    assemble_history,
    clamp_item,
    estimate_tokens,
    format_preamble,
    load_preferences,
)

MODULE = "src.app.core.llm.context"


def _rows_desc(contents_with_seq):
    """get_multi returns newest-first by seq."""
    return [{"seq": seq, "role": "user", "content": content} for seq, content in contents_with_seq]


def test_estimate_tokens_is_char_over_four():
    assert estimate_tokens("") == 1
    assert estimate_tokens("12345678") == 3


class TestAssembleHistory:
    @pytest.mark.asyncio
    async def test_everything_within_budget_keeps_all_turns_and_does_not_fold(self, mock_db):
        rows = _rows_desc([(2, "second"), (1, "first")])
        conversation = {"id": uuid4(), "summary": None, "summary_through_seq": None}

        with (
            patch(f"{MODULE}.crud_messages.get_multi", new=AsyncMock(return_value={"data": rows})),
            patch(f"{MODULE}.crud_conversations.update", new=AsyncMock()) as update,
            patch(f"{MODULE}._complete_text", new=AsyncMock()) as fold,
        ):
            out = await assemble_history(mock_db, uuid4(), conversation)

        assert [t["content"] for t in out.tail] == ["first", "second"]
        assert out.summary is None
        fold.assert_not_awaited()
        update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_overflow_folds_older_turns_and_persists_watermark(self, mock_db):
        # Four turns; a tiny budget keeps only the newest verbatim, the rest fold.
        rows = _rows_desc([(4, "dddd"), (3, "cccc"), (2, "bbbb"), (1, "aaaa")])
        conversation = {"id": uuid4(), "summary": None, "summary_through_seq": None}

        with (
            patch(f"{MODULE}.crud_messages.get_multi", new=AsyncMock(return_value={"data": rows})),
            patch(f"{MODULE}.crud_conversations.update", new=AsyncMock()) as update,
            patch(f"{MODULE}._complete_text", new=AsyncMock(return_value="FOLDED")),
            patch.object(context.settings, "CHAT_HISTORY_TOKEN_BUDGET", 2),
        ):
            out = await assemble_history(mock_db, uuid4(), conversation)

        assert [t["seq"] for t in out.tail] == [4]
        assert out.summary == "FOLDED"
        update.assert_awaited_once()
        assert update.call_args.kwargs["object"] == {"summary": "FOLDED", "summary_through_seq": 3}

    @pytest.mark.asyncio
    async def test_already_folded_turns_are_not_refolded(self, mock_db):
        rows = _rows_desc([(4, "dddd"), (3, "cccc"), (2, "bbbb"), (1, "aaaa")])
        conversation = {"id": uuid4(), "summary": "old", "summary_through_seq": 2}

        fold = AsyncMock(return_value="FOLDED")
        with (
            patch(f"{MODULE}.crud_messages.get_multi", new=AsyncMock(return_value={"data": rows})),
            patch(f"{MODULE}.crud_conversations.update", new=AsyncMock()),
            patch(f"{MODULE}._fold", new=fold),
            patch.object(context.settings, "CHAT_HISTORY_TOKEN_BUDGET", 2),
        ):
            await assemble_history(mock_db, uuid4(), conversation)

        # Only seq 3 is between the watermark (2) and the tail (seq 4) — seq 1/2 already folded.
        folded_turns = fold.call_args.args[1]
        assert [t["seq"] for t in folded_turns] == [3]

    @pytest.mark.asyncio
    async def test_empty_conversation_returns_stored_summary_and_no_tail(self, mock_db):
        conversation = {"id": uuid4(), "summary": "carried", "summary_through_seq": 9}
        with patch(f"{MODULE}.crud_messages.get_multi", new=AsyncMock(return_value={"data": []})):
            out = await assemble_history(mock_db, uuid4(), conversation)
        assert out.tail == []
        assert out.summary == "carried"


class TestClampItem:
    @pytest.mark.asyncio
    async def test_short_item_passes_through(self):
        with patch(f"{MODULE}._complete_text", new=AsyncMock()) as summarize:
            out = await clamp_item("short enough", uuid4())
        assert out == "short enough"
        summarize.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_oversized_item_keeps_head_tail_and_summarizes_middle(self):
        text = "H" * 10 + "M" * 200 + "T" * 10
        with (
            patch(f"{MODULE}._complete_text", new=AsyncMock(return_value="MID")),
            patch.object(context.settings, "CHAT_MAX_ITEM_TOKENS", 5),
        ):
            out = await clamp_item(text, uuid4())
        assert out.startswith("HHHH")
        assert out.endswith("TTTT")
        assert "…[MID]…" in out


def _pref(detail):
    return {"category": "c", "detail": detail}


class TestLoadPreferences:
    @pytest.mark.asyncio
    async def test_flattens_dedupes_and_caps(self):
        db = MagicMock()
        scalar_result = MagicMock()
        scalar_result.scalars.return_value.all.return_value = [
            [_pref("mornings"), _pref("tea")],
            [_pref("tea"), _pref("cycling")],
            [],
        ]
        db.execute = AsyncMock(return_value=scalar_result)

        with patch.object(context.settings, "CHAT_MAX_PREFERENCES", 10):
            prefs = await load_preferences(db, uuid4())

        assert prefs == ["mornings", "tea", "cycling"]

    @pytest.mark.asyncio
    async def test_caps_at_the_limit(self):
        db = MagicMock()
        scalar_result = MagicMock()
        scalar_result.scalars.return_value.all.return_value = [[_pref("a"), _pref("b"), _pref("c")]]
        db.execute = AsyncMock(return_value=scalar_result)

        with patch.object(context.settings, "CHAT_MAX_PREFERENCES", 2):
            prefs = await load_preferences(db, uuid4())

        assert prefs == ["a", "b"]


class TestFormatPreamble:
    def test_name_and_preferences(self):
        out = format_preamble({"first_name": "Tola"}, ["mornings"])
        assert out is not None
        assert "Tola" in out and "mornings" in out

    def test_nothing_returns_none(self):
        assert format_preamble({"first_name": ""}, []) is None
        assert format_preamble(None, []) is None
