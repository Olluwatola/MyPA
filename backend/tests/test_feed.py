"""Unit tests for api/v1/feed.py — required proof (h): history pages stably by `seq` (newest
first, `before` cursor) and shows a briefing as answered after a pick; plus the response
route's rules (once only, today only, shown options only, owner only)."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Request, Response
from pydantic import ValidationError
from uuid6 import uuid7

from src.app.api.v1.feed import read_feed, write_feed_response
from src.app.core.exceptions.http_exceptions import BadRequestException, ForbiddenException, NotFoundException
from src.app.schemas.message import FeedResponseCreate

MODULE = "src.app.api.v1.feed"


def _request(if_none_match: str | None = None) -> Request:
    headers = [(b"if-none-match", if_none_match.encode())] if if_none_match else []
    return Request({"type": "http", "method": "GET", "path": "/api/v1/feed", "headers": headers})


def _row(seq: int, **overrides) -> dict:
    return {
        "id": uuid7(),
        "seq": seq,
        "role": "assistant",
        "type": "briefing",
        "channel": "in_app",
        "content": f"message {seq}",
        "created_at": datetime.now(UTC),
        "resolved_at": None,
    } | overrides


class _FakeCursorCrud:
    """Same paging rule as FastCRUD 0.19.2's `get_multi_by_cursor` (checked in .venv):
    `seq < cursor` for desc, `next_cursor` only when the page is full."""

    def __init__(self, rows: list[dict]):
        self.rows = rows

    async def get_multi_by_cursor(self, db, cursor, limit, schema_to_select, sort_column, sort_order, **filters):
        assert (sort_column, sort_order) == ("seq", "desc")
        ordered = sorted(self.rows, key=lambda r: r["seq"], reverse=True)
        page = [r for r in ordered if not cursor or r["seq"] < cursor][:limit]
        return {"data": page, "next_cursor": page[-1]["seq"] if len(page) == limit else None}


class TestReadFeed:
    @pytest.mark.asyncio
    async def test_query_shape(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_messages") as mock_crud:
            mock_crud.get_multi_by_cursor = AsyncMock(return_value={"data": [], "next_cursor": None})
            payload = await read_feed(_request(), Response(), current_user_dict, mock_db, before=812, limit=30)
        kwargs = mock_crud.get_multi_by_cursor.call_args.kwargs
        assert kwargs["cursor"] == 812 and kwargs["limit"] == 30
        assert kwargs["sort_column"] == "seq" and kwargs["sort_order"] == "desc"
        assert kwargs["user_id"] == current_user_dict["id"]
        assert payload == {"data": [], "next_before": None}

    @pytest.mark.asyncio
    async def test_conversation_id_filters_the_page(self, mock_db, current_user_dict):
        """Feature Fb: a conversation_id scopes the cursor page to that thread; omitted, it isn't passed."""
        conv_id = uuid7()
        with patch(f"{MODULE}.crud_messages") as mock_crud:
            mock_crud.get_multi_by_cursor = AsyncMock(return_value={"data": [], "next_cursor": None})
            await read_feed(_request(), Response(), current_user_dict, mock_db, conversation_id=conv_id)
            scoped = mock_crud.get_multi_by_cursor.call_args.kwargs
            await read_feed(_request(), Response(), current_user_dict, mock_db)
            flat = mock_crud.get_multi_by_cursor.call_args.kwargs
        assert scoped["conversation_id"] == conv_id
        assert "conversation_id" not in flat

    @pytest.mark.asyncio
    async def test_pages_stay_stable_when_a_new_message_arrives(self, mock_db, current_user_dict):
        """(h) page 2 is exactly the rows below page 1's last seq — a new row in between
        doesn't repeat or skip anything."""
        fake = _FakeCursorCrud([_row(seq) for seq in range(1, 6)])
        with patch(f"{MODULE}.crud_messages", new=fake):
            first = await read_feed(_request(), Response(), current_user_dict, mock_db, before=None, limit=2)
            fake.rows.append(_row(6))  # arrives between the two page loads
            second = await read_feed(
                _request(), Response(), current_user_dict, mock_db, before=first["next_before"], limit=2
            )
            last = await read_feed(
                _request(), Response(), current_user_dict, mock_db, before=second["next_before"], limit=2
            )
        assert [r["seq"] for r in first["data"]] == [5, 4]
        assert [r["seq"] for r in second["data"]] == [3, 2]
        assert [r["seq"] for r in last["data"]] == [1]
        assert last["next_before"] is None

    @pytest.mark.asyncio
    async def test_unchanged_page_is_a_304(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_messages") as mock_crud:
            mock_crud.get_multi_by_cursor = AsyncMock(return_value={"data": [], "next_cursor": None})
            response = Response()
            await read_feed(_request(), response, current_user_dict, mock_db, before=None, limit=30)
            again = await read_feed(
                _request(response.headers["ETag"]), Response(), current_user_dict, mock_db, before=None, limit=30
            )
        assert again.status_code == 304


class TestFeedResponseCreate:
    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"option_id": "1", "text": "gym"},
            {"text": ""},
            {"extra": 1},
            {"option_ids": ["1"], "option_id": "2"},  # can't mix single + multi
            {"option_ids": []},  # multi with nothing picked and no text
        ],
    )
    def test_rejects_invalid_answers(self, body):
        with pytest.raises(ValidationError):
            FeedResponseCreate(**body)

    @pytest.mark.parametrize(
        "body",
        [
            {"option_id": "1"},
            {"text": "gym"},
            {"option_ids": ["1", "2"]},  # multi-select
            {"option_ids": [], "text": "my own answer"},  # only free text on a multi
            {"option_ids": ["1"], "text": "and this too"},  # compose: checks + free text
        ],
    )
    def test_accepts_valid_answers(self, body):
        FeedResponseCreate(**body)


class TestWriteFeedResponse:
    async def _call(self, mock_db, current_user_dict, message, outcome="accepted", after=None, body=None):
        with (
            patch(f"{MODULE}.crud_messages") as mock_crud,
            patch(f"{MODULE}.record_briefing_pick", new=AsyncMock(return_value=outcome)) as mock_pick,
            patch(f"{MODULE}.queue") as mock_queue,
        ):
            mock_crud.get = AsyncMock(side_effect=[message, after or message])
            result = await write_feed_response(
                message_id=message["id"] if message else uuid7(),
                body=body or FeedResponseCreate(option_id="2"),
                current_user=current_user_dict,
                db=mock_db,
            )
        return result, mock_pick, mock_queue

    @pytest.mark.asyncio
    async def test_pick_is_accepted_and_shown_answered(self, mock_db, current_user_dict):
        """(h) the row returned after a pick shows it answered."""
        message = _row(1, user_id=current_user_dict["id"])
        answered = message | {"resolved_at": datetime.now(UTC), "resolved_option_id": "2", "resolved_channel": "in_app"}
        result, mock_pick, mock_queue = await self._call(mock_db, current_user_dict, message, after=answered)
        assert result["accepted"] is True
        assert result["message"]["resolved_option_id"] == "2"
        kwargs = mock_pick.call_args.kwargs
        assert kwargs["channel"] == "in_app" and kwargs["option_id"] == "2"
        assert kwargs["follow_up_queue"] is mock_queue.pool

    @pytest.mark.asyncio
    async def test_second_pick_is_not_accepted_and_changes_nothing(self, mock_db, current_user_dict):
        message = _row(1, user_id=current_user_dict["id"], resolved_option_id="1")
        result, _, _ = await self._call(mock_db, current_user_dict, message, outcome="already_answered")
        assert result["accepted"] is False
        assert result["message"]["resolved_option_id"] == "1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome", ["invalid_option", "not_today"])
    async def test_bad_picks_are_400(self, mock_db, current_user_dict, outcome):
        with pytest.raises(BadRequestException):
            await self._call(mock_db, current_user_dict, _row(1, user_id=current_user_dict["id"]), outcome=outcome)

    @pytest.mark.asyncio
    async def test_non_briefing_is_400(self, mock_db, current_user_dict):
        message = _row(1, user_id=current_user_dict["id"], type="text")
        with pytest.raises(BadRequestException):
            await self._call(mock_db, current_user_dict, message)

    @pytest.mark.asyncio
    async def test_other_users_message_is_403(self, mock_db, current_user_dict):
        with pytest.raises(ForbiddenException):
            await self._call(mock_db, current_user_dict, _row(1, user_id=uuid7()))

    @pytest.mark.asyncio
    async def test_missing_message_is_404(self, mock_db, current_user_dict):
        with pytest.raises(NotFoundException):
            await self._call(mock_db, current_user_dict, None)
