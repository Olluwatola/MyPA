"""One path for every briefing pick — a Telegram button, an in-app pill, or a typed reply.

A pick is saved on the briefing message once (the PRD's "decision-history record", kept for
Phase 3 learning) and gets one short, focused follow-up. Nothing else changes: no task or goal
is touched (decided 2026-10-07)."""

import uuid as uuid_pkg
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Literal

from arq import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...schemas.conversation import ConversationRead
from ...schemas.message import BriefingPickDraft, MessageChannel, MessageCreateInternal
from ..feed.resolution import resolve_message
from ..logger import logging
from .corrections import capture_briefing_correction
from .schedule import local_now_for

logger = logging.getLogger(__name__)

PickOutcome = Literal["accepted", "already_answered", "not_today", "invalid_option"]

CALLBACK_PREFIX = "brf:"


def briefing_callback_data(message_id: uuid_pkg.UUID | str, option_id: str) -> str:
    """At most 42 bytes ("brf:" + uuid + ":" + one digit) — under Telegram's 64-byte limit."""
    return f"{CALLBACK_PREFIX}{message_id}:{option_id}"


def parse_briefing_callback(data: str) -> tuple[uuid_pkg.UUID, str] | None:
    if not data.startswith(CALLBACK_PREFIX):
        return None
    message_id, _, option_id = data.removeprefix(CALLBACK_PREFIX).partition(":")
    if not option_id:
        return None
    try:
        return uuid_pkg.UUID(message_id), option_id
    except ValueError:
        return None


async def record_briefing_pick(
    db: AsyncSession,
    user: Mapping[str, Any],
    briefing: Mapping[str, Any],
    *,
    option_id: str | None,
    text: str | None,
    channel: MessageChannel,
    follow_up_queue: ArqRedis | None,
) -> PickOutcome:
    """Only today's briefing can be answered (directions for a past day are stale), only with
    an option it actually showed, and only once. A tap passes `follow_up_queue` and gets its
    follow-up from its own job; a typed pick passes None — its follow-up is the chat reply the
    caller already stored."""
    # "Today's" is the briefing's conversation date — the day's daily_briefing conversation
    # carries briefing_date (the message itself no longer does).
    conversation = await crud_conversations.get(
        db=db, id=briefing["conversation_id"], schema_to_select=ConversationRead
    )
    if not conversation or conversation["briefing_date"] != local_now_for(user, datetime.now(UTC)).date():
        return "not_today"
    if option_id is not None and option_id not in {o["id"] for o in briefing["options"] or []}:
        return "invalid_option"

    accepted = await resolve_message(db, briefing["id"], user["id"], option_id=option_id, text=text, channel=channel)
    if not accepted:
        return "already_answered"
    if follow_up_queue is not None:
        await follow_up_queue.enqueue_job(
            "send_briefing_follow_up", str(briefing["id"]), _job_id=f"briefing-follow-up:{briefing['id']}"
        )
    return "accepted"


async def apply_typed_pick(
    db: AsyncSession,
    user: Mapping[str, Any],
    briefing: Mapping[str, Any],
    pick: BriefingPickDraft,
    *,
    user_text: str,
    channel: MessageChannel,
) -> str | None:
    """A typed reply the chat step recognised as a pick: saved in the user's own words. The chat
    reply is the follow-up — the caller already stored it as the conversation's next assistant
    message (one unified store now), so there is no separate follow-up copy to write. The future
    in-app send-message endpoint calls exactly this after its own `generate_conversation_reply`.

    Known edge: if a tap won the race (`already_answered`), the reply may refer to a different
    choice than the one stored. Rare and harmless; logged.

    Returns the standing rule this reply saved, if any, so the caller can name it."""
    outcome = await record_briefing_pick(
        db,
        user,
        briefing,
        option_id=pick.option_id if pick.kind == "option" else None,
        text=user_text,
        channel=channel,
        follow_up_queue=None,
    )
    if outcome != "accepted":
        logger.info(f"Typed briefing pick for user {user['id']} not saved: {outcome}.")
        return None
    # The typed reply may also carry a standing correction ("stop surfacing X", "deadlines
    # first") — capture it so the next briefing follows it (§2b). Best-effort.
    return await capture_briefing_correction(db, user["id"], user_text)


async def save_follow_up(db: AsyncSession, briefing: Mapping[str, Any], text: str) -> None:
    """The tapped-pick follow-up: one assistant message threaded to the briefing, in the briefing's
    conversation. Threaded (`reply_to_id`) so `send_briefing_follow_up`'s idempotency check finds
    it; it's an ordinary chat turn the user just read, so the next chat reply sees it in history."""
    await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=briefing["user_id"],
            conversation_id=briefing["conversation_id"],
            role="assistant",
            type="text",
            channel=briefing["resolved_channel"],
            content=text,
            reply_to_id=briefing["id"],
        ),
    )
