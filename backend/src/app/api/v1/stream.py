"""The in-app live stream (Feature Fb): one Server-Sent-Events connection per user. On connect it
flushes any `message` rows the client missed (everything with `seq >` its `Last-Event-ID`) straight
from the DB, then switches to the Redis pub/sub channel for live pushes. The DB rows stay the source
of truth; pub/sub is only the live nudge, and the replay-from-DB is what makes a (re)connect reliable
(a dropped publish is recovered on the next connect).

Auth: a browser `EventSource` can't set an `Authorization` header, so the access token is accepted as
a short-lived `?token=` query param, validated exactly like the bearer token (same `verify_token`).
It is never logged. HTTPS-only in deployment (the token is otherwise in the URL) — the cookie-less
`?token=` matches the in-memory-access-token design (D-…/N-48).
"""

import json
import uuid as uuid_pkg
from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from ...core.db.database import local_session
from ...core.exceptions.http_exceptions import UnauthorizedException
from ...core.realtime.stream import encode_agent_step, encode_event, stream_channel
from ...core.security import TokenType, decode_token_ignoring_expiry, issued_before_password_change, verify_token
from ...core.utils import cache
from ...crud.crud_messages import crud_messages
from ...crud.crud_users import crud_users
from ...schemas.message import MessageRead

router = APIRouter(prefix="/stream", tags=["stream"])

# How long a missed-message replay may be at once (a brief disconnect's overlap is tiny). A longer gap
# is covered by the client refetching GET /feed. shortcut: fixed cap; raise it if long gaps bite.
REPLAY_LIMIT = 200
# Idle gap between `: keep-alive` comments — keeps the connection (and any proxy) from going idle.
KEEPALIVE_SECONDS = 15.0


def _parse_seq(value: str | None) -> int | None:
    """A `Last-Event-ID` (header or `?last_event_id`) back to a `seq`, or `None` when absent/garbage
    (then nothing is replayed — a fresh client has already loaded history via GET /feed)."""
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


async def _authenticate(token: str) -> dict:
    """Validate the `?token=` access token the same way the bearer dependency does, in a short-lived
    session so no DB connection is held open for the stream's lifetime."""
    async with local_session() as db:
        token_data = await verify_token(token, TokenType.ACCESS, db)
        if token_data is None:
            raise UnauthorizedException("User not authenticated.")
        try:
            user_id = uuid_pkg.UUID(token_data.sub)
        except ValueError:
            raise UnauthorizedException("User not authenticated.") from None
        user = await crud_users.get(db=db, id=user_id)
    if not user:
        raise UnauthorizedException("User not authenticated.")
    return user  # type: ignore[return-value]


async def _replay(user_id: uuid_pkg.UUID, after_seq: int) -> AsyncGenerator[str, None]:
    """Flush the rows the client missed — `seq > after_seq`, oldest first — in its own short session."""
    async with local_session() as db:
        result = await crud_messages.get_multi(
            db=db,
            user_id=user_id,
            seq__gt=after_seq,
            sort_columns="seq",
            sort_orders="asc",
            limit=REPLAY_LIMIT,
            schema_to_select=MessageRead,
            return_total_count=False,
        )
    for row in result["data"]:  # type: ignore[union-attr]
        yield encode_event(row)


async def _signed_out(token: str) -> bool:
    """A password change since this stream's token was issued. Expiry alone doesn't close an open stream."""
    payload = decode_token_ignoring_expiry(token)
    async with local_session() as db:
        return payload is None or await issued_before_password_change(payload, db)


async def _event_stream(
    request: Request, user_id: uuid_pkg.UUID, after_seq: int | None, token: str
) -> AsyncGenerator[str, None]:
    """Replay (if the client sent a `Last-Event-ID`) then subscribe. Duplicates across the two paths
    are deduped client-side by `seq`. Unsubscribes and closes the pub/sub connection on disconnect so
    nothing leaks."""
    if after_seq is not None:
        async for event in _replay(user_id, after_seq):
            yield event

    assert cache.client is not None, "Redis cache client not initialized."
    pubsub = cache.client.pubsub()
    await pubsub.subscribe(stream_channel(user_id))
    try:
        while True:
            if await request.is_disconnected():
                break
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=KEEPALIVE_SECONDS)
            if message is None:
                if await _signed_out(token):
                    break
                yield ": keep-alive\n\n"
                continue
            data = message["data"]
            if isinstance(data, bytes):
                data = data.decode()
            payload = json.loads(data)
            # Ephemeral action-trace steps (no seq, never replayed) vs. persisted message rows.
            yield encode_agent_step(payload) if payload.get("kind") == "agent_step" else encode_event(payload)
    finally:
        await pubsub.unsubscribe(stream_channel(user_id))
        await pubsub.aclose()  # type: ignore[attr-defined]


@router.get("")
async def stream(
    request: Request,
    token: Annotated[str, Query()],
    last_event_id: Annotated[str | None, Query()] = None,
) -> StreamingResponse:
    """`text/event-stream`. Resumes from the `Last-Event-ID` header if the browser auto-reconnected,
    else from `?last_event_id`."""
    user = await _authenticate(token)
    after_seq = _parse_seq(request.headers.get("last-event-id")) or _parse_seq(last_event_id)
    return StreamingResponse(
        _event_stream(request, user["id"], after_seq, token),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )
