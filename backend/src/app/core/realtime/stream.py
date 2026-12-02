"""In-app live-stream fan-out (Feature Fb). A committed, in-app-visible message is PUBLISHed to the
user's per-user Redis channel; the SSE endpoint (`api/v1/stream.py`) SUBSCRIBEs and relays it.

Pub/sub is an at-most-once nudge, never the record: the `message` rows in Postgres stay the source of
truth, and the SSE endpoint's `Last-Event-ID` replay-from-DB on (re)connect is what makes delivery
reliable. A publish is therefore best-effort — a failure is swallowed, because the message is already
committed and the client still gets it on its next replay. Publish and subscribe both run on the cache
Redis (`core/utils/cache.py`'s `client`), so they always hit the same instance regardless of the
queue Redis config."""

import json
import uuid as uuid_pkg
from typing import Any

from fastapi.encoders import jsonable_encoder
from redis.asyncio import Redis

from ..logger import logging

logger = logging.getLogger(__name__)

STREAM_CHANNEL_PREFIX = "mypa:stream"


def stream_channel(user_id: uuid_pkg.UUID) -> str:
    """The per-user pub/sub channel. One per user — the browser opens a single `EventSource`."""
    return f"{STREAM_CHANNEL_PREFIX}:{user_id}"


def encode_event(message_row: dict[str, Any]) -> str:
    """One `MessageRead`-shaped row as an SSE event. `id:` is the message `seq` (the same monotonic
    cursor `GET /feed` pages by), so the browser echoes it back as `Last-Event-ID` and the client
    dedupes replay against live by `seq`."""
    return f"id: {message_row['seq']}\ndata: {json.dumps(jsonable_encoder(message_row))}\n\n"


async def publish_message(redis: Redis, user_id: uuid_pkg.UUID, message_row: dict[str, Any]) -> None:
    """Publish one committed in-app-visible message to the user's live stream. Best-effort: the row is
    already durable, so a Redis hiccup here must never fail the producer that composed it — the client
    recovers the message via the `Last-Event-ID` replay on its next connect."""
    try:
        await redis.publish(stream_channel(user_id), json.dumps(jsonable_encoder(message_row)))
    except Exception:
        logger.warning(f"SSE publish failed for user {user_id}; message {message_row.get('seq')} rides the replay.")
