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

# Tool name -> the human phrase shown in the in-app action trace (the "thinking" indicator). Privacy:
# derived from the tool NAME only, never its arguments or observation, so no user content leaks onto
# the stream. An unmapped tool falls back to a generic phrase.
AGENT_STEP_PHRASES = {
    "search_tasks": "Checking your tasks",
    "list_goals": "Reviewing your goals",
    "get_item_origin": "Tracing where that came from",
    "search_memory": "Searching what I remember",
    "read_calendar": "Checking your calendar",
    "simulate_schedule": "Checking for conflicts",
    "create_task": "Adding a task",
    "complete_task": "Completing a task",
    "create_goal": "Adding a goal",
    "update_goal_status": "Updating a goal",
    "link_task_to_goal": "Linking a task to a goal",
    "ask_user": "Asking you something",
    "read_notion_clarification": "Reading the Notion block",
    "link_notion_block_to_goal": "Filing the Notion block",
}


def agent_step_phrase(tool_name: str) -> str:
    return AGENT_STEP_PHRASES.get(tool_name, "Working on it")


def stream_channel(user_id: uuid_pkg.UUID) -> str:
    """The per-user pub/sub channel. One per user — the browser opens a single `EventSource`."""
    return f"{STREAM_CHANNEL_PREFIX}:{user_id}"


def encode_event(message_row: dict[str, Any]) -> str:
    """One `MessageRead`-shaped row as an SSE event. `id:` is the message `seq` (the same monotonic
    cursor `GET /feed` pages by), so the browser echoes it back as `Last-Event-ID` and the client
    dedupes replay against live by `seq`."""
    return f"id: {message_row['seq']}\ndata: {json.dumps(jsonable_encoder(message_row))}\n\n"


def encode_agent_step(payload: dict[str, Any]) -> str:
    """An ephemeral action-trace step as a NAMED SSE event with NO `id:` line — so it never advances
    the client's `Last-Event-ID` and is never replayed from the DB (it isn't a persisted row). The
    browser routes it via `addEventListener('agent_step')`, separate from the `onmessage` message path."""
    return f"event: agent_step\ndata: {json.dumps(jsonable_encoder(payload))}\n\n"


async def publish_agent_step(
    redis: Redis, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID, tool_name: str, step: int
) -> None:
    """Publish one ephemeral action-trace step (the tool the agent is about to run) to the user's live
    stream. Carries a mapped human phrase, never the tool's arguments. Purely best-effort and never
    persisted — a drop just means one fewer 'thinking' line — so any failure is swallowed."""
    payload = {
        "kind": "agent_step",
        "conversation_id": str(conversation_id),
        "step": step,
        "text": agent_step_phrase(tool_name),
    }
    try:
        await redis.publish(stream_channel(user_id), json.dumps(payload))
    except Exception:
        logger.debug(f"agent_step publish dropped for user {user_id} (ephemeral, no replay).")


async def publish_message(redis: Redis, user_id: uuid_pkg.UUID, message_row: dict[str, Any]) -> None:
    """Publish one committed in-app-visible message to the user's live stream. Best-effort: the row is
    already durable, so a Redis hiccup here must never fail the producer that composed it — the client
    recovers the message via the `Last-Event-ID` replay on its next connect."""
    try:
        await redis.publish(stream_channel(user_id), json.dumps(jsonable_encoder(message_row)))
    except Exception:
        logger.warning(f"SSE publish failed for user {user_id}; message {message_row.get('seq')} rides the replay.")
