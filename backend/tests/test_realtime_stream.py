"""Unit tests for core/realtime/stream.py — the SSE fan-out primitives: the per-user channel name,
the event encoding (id = seq, JSON-encoded body), and that a publish is best-effort (a Redis error
never propagates, because the row is already durable and rides the Last-Event-ID replay)."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from uuid6 import uuid7

from src.app.core.realtime.stream import encode_event, publish_message, stream_channel


def _row(seq: int = 7) -> dict:
    return {"id": uuid7(), "seq": seq, "content": "hi", "created_at": datetime.now(UTC)}


def test_stream_channel_is_per_user():
    uid = uuid4()
    assert stream_channel(uid) == f"mypa:stream:{uid}"


def test_encode_event_sets_id_to_seq_and_json_body():
    row = _row(42)
    event = encode_event(row)
    assert event.startswith("id: 42\ndata: ")
    assert event.endswith("\n\n")
    body = json.loads(event.split("data: ", 1)[1].strip())
    assert body["seq"] == 42 and body["content"] == "hi"
    # UUID/datetime are JSON-encoded (jsonable_encoder), not left as objects.
    assert isinstance(body["id"], str)


class TestPublishMessage:
    @pytest.mark.asyncio
    async def test_publishes_json_to_the_users_channel(self):
        redis, uid, row = AsyncMock(), uuid4(), _row(5)
        await publish_message(redis, uid, row)
        channel, payload = redis.publish.call_args.args
        assert channel == f"mypa:stream:{uid}"
        assert json.loads(payload)["seq"] == 5

    @pytest.mark.asyncio
    async def test_publish_failure_is_swallowed(self):
        """Best-effort: the row is committed, so a Redis hiccup must not fault the producer."""
        redis = AsyncMock()
        redis.publish = AsyncMock(side_effect=ConnectionError("redis down"))
        await publish_message(redis, uuid4(), _row())  # must not raise
