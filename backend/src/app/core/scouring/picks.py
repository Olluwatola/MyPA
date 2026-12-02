"""Scouring pick handling (Feature 1.12): the `scr:` Telegram callback shape and recording a
choice, mirroring core/briefing/picks.py. A task choice resolves the message and enqueues the
calendar write; Rest (and the ambient wellness line) resolve with nothing created — silence is
already Rest, and an explicit Rest tap is just the recorded version of it.
"""

import uuid as uuid_pkg
from collections.abc import Mapping
from typing import Any, Literal

from arq import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession

from ...schemas.message import MessageChannel
from ..feed.resolution import resolve_message
from ..logger import logging

logger = logging.getLogger(__name__)

ScouringOutcome = Literal["accepted", "already_answered", "invalid_option"]

CALLBACK_PREFIX = "scr:"


def scouring_callback_data(message_id: uuid_pkg.UUID | str, option_id: str) -> str:
    """At most 42 bytes ("scr:" + uuid + ":" + one digit) — under Telegram's 64-byte limit."""
    return f"{CALLBACK_PREFIX}{message_id}:{option_id}"


def parse_scouring_callback(data: str) -> tuple[uuid_pkg.UUID, str] | None:
    if not data.startswith(CALLBACK_PREFIX):
        return None
    message_id, _, option_id = data.removeprefix(CALLBACK_PREFIX).partition(":")
    if not option_id:
        return None
    try:
        return uuid_pkg.UUID(message_id), option_id
    except ValueError:
        return None


async def record_scouring_pick(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    message: Mapping[str, Any],
    *,
    option_id: str,
    channel: MessageChannel,
    apply_queue: ArqRedis | None,
) -> ScouringOutcome:
    """Resolve the suggestion (the generic one-winner UPDATE) and, when the chosen option is a task,
    enqueue the calendar write. Only an option the message showed is valid; a second tap loses the
    race and returns `already_answered` (idempotent — `apply_scouring_choice` is guarded too)."""
    if option_id not in {option["id"] for option in message["options"] or []}:
        return "invalid_option"
    accepted = await resolve_message(db, message["id"], user_id, option_id=option_id, text=None, channel=channel)
    if not accepted:
        return "already_answered"

    option_tasks = (message["payload"] or {}).get("option_tasks", {})
    if option_tasks.get(option_id) is not None and apply_queue is not None:
        await apply_queue.enqueue_job(
            "apply_scouring_choice", str(message["id"]), _job_id=f"scouring-apply:{message['id']}"
        )
    return "accepted"
