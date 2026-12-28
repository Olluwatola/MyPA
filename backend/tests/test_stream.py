"""Unit tests for api/v1/stream.py — the SSE endpoint (Feature Fb): Last-Event-ID parsing, the
?token= auth, the replay-from-DB (flushes seq > last), and the live pub/sub loop (a published message
reaches the client, the subscription is cleaned up on disconnect)."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from uuid6 import uuid7

from src.app.api.v1 import stream
from src.app.core.exceptions.http_exceptions import UnauthorizedException

MODULE = "src.app.api.v1.stream"


def _row(seq: int) -> dict:
    return {"id": uuid7(), "seq": seq, "content": f"m{seq}", "created_at": datetime.now(UTC)}


class _CM:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *exc):
        return False


class TestParseSeq:
    @pytest.mark.parametrize("value,expected", [("42", 42), (None, None), ("", None), ("nope", None), ("0", 0)])
    def test_parse(self, value, expected):
        assert stream._parse_seq(value) == expected


class TestAuthenticate:
    @pytest.mark.asyncio
    async def test_valid_token_returns_user(self):
        uid = uuid4()
        user = {"id": uid}
        with (
            patch(f"{MODULE}.local_session", new=lambda: _CM(AsyncMock())),
            patch(f"{MODULE}.verify_token", new=AsyncMock(return_value=SimpleNamespace(sub=str(uid)))),
            patch(f"{MODULE}.crud_users") as users,
        ):
            users.get = AsyncMock(return_value=user)
            assert await stream._authenticate("tok") is user

    @pytest.mark.asyncio
    async def test_bad_token_is_401(self):
        with (
            patch(f"{MODULE}.local_session", new=lambda: _CM(AsyncMock())),
            patch(f"{MODULE}.verify_token", new=AsyncMock(return_value=None)),
        ):
            with pytest.raises(UnauthorizedException):
                await stream._authenticate("tok")

    @pytest.mark.asyncio
    async def test_unknown_user_is_401(self):
        with (
            patch(f"{MODULE}.local_session", new=lambda: _CM(AsyncMock())),
            patch(f"{MODULE}.verify_token", new=AsyncMock(return_value=SimpleNamespace(sub=str(uuid4())))),
            patch(f"{MODULE}.crud_users") as users,
        ):
            users.get = AsyncMock(return_value=None)
            with pytest.raises(UnauthorizedException):
                await stream._authenticate("tok")


class TestReplay:
    @pytest.mark.asyncio
    async def test_flushes_rows_after_the_cursor_as_events(self):
        rows = [_row(6), _row(7)]
        with (
            patch(f"{MODULE}.local_session", new=lambda: _CM(AsyncMock())),
            patch(f"{MODULE}.crud_messages") as msgs,
        ):
            msgs.get_multi = AsyncMock(return_value={"data": rows})
            events = [e async for e in stream._replay(uuid4(), 5)]
        kwargs = msgs.get_multi.call_args.kwargs
        assert kwargs["seq__gt"] == 5 and kwargs["sort_orders"] == "asc"
        assert events[0].startswith("id: 6\n") and events[1].startswith("id: 7\n")


class TestEventStream:
    @pytest.mark.asyncio
    async def test_published_message_reaches_the_client_then_cleans_up(self):
        uid = uuid4()
        published = _row(9)
        pubsub = AsyncMock()
        pubsub.get_message = AsyncMock(return_value={"data": json.dumps({"seq": 9, "content": "m9"})})
        cache = SimpleNamespace(client=SimpleNamespace(pubsub=Mock(return_value=pubsub)))
        request = Mock()
        request.is_disconnected = AsyncMock(side_effect=[False, True])  # one live message, then disconnect

        with patch(f"{MODULE}.cache", new=cache):
            events = [e async for e in stream._event_stream(request, uid, after_seq=None, token="t")]

        assert any(e.startswith("id: 9\n") for e in events)
        pubsub.subscribe.assert_awaited_once_with(f"mypa:stream:{uid}")
        pubsub.unsubscribe.assert_awaited_once_with(f"mypa:stream:{uid}")
        pubsub.aclose.assert_awaited_once()
        assert published["seq"] == 9  # sanity: the id emitted matches the published seq

    @pytest.mark.asyncio
    async def test_idle_yields_keepalive(self):
        pubsub = AsyncMock()
        pubsub.get_message = AsyncMock(return_value=None)  # timed out = idle
        cache = SimpleNamespace(client=SimpleNamespace(pubsub=Mock(return_value=pubsub)))
        request = Mock()
        request.is_disconnected = AsyncMock(side_effect=[False, True])

        with patch(f"{MODULE}.cache", new=cache), patch(f"{MODULE}._signed_out", AsyncMock(return_value=False)):
            events = [e async for e in stream._event_stream(request, uuid4(), after_seq=None, token="t")]
        assert events == [": keep-alive\n\n"]

    @pytest.mark.asyncio
    async def test_a_password_change_closes_an_open_stream(self):
        pubsub = AsyncMock()
        pubsub.get_message = AsyncMock(return_value=None)
        cache = SimpleNamespace(client=SimpleNamespace(pubsub=Mock(return_value=pubsub)))
        request = Mock()
        request.is_disconnected = AsyncMock(return_value=False)

        with patch(f"{MODULE}.cache", new=cache), patch(f"{MODULE}._signed_out", AsyncMock(return_value=True)):
            events = [e async for e in stream._event_stream(request, uuid4(), after_seq=None, token="t")]
        assert events == []
        pubsub.aclose.assert_awaited_once()
