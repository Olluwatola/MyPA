"""One path for every briefing pick — a Telegram button, an in-app pill, or a typed reply.

A pick is saved on the briefing row once (the PRD's "decision-history record", kept for
Phase 3 learning) and gets one short, focused follow-up. Nothing else changes: no task or goal
is touched (decided 2026-10-07)."""

import uuid as uuid_pkg
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Literal

from arq import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_conversation_messages import crud_conversation_messages
from ...crud.crud_feed_messages import crud_feed_messages
from ...schemas.conversation_message import BriefingPickDraft, ConversationMessageCreate
from ...schemas.feed_message import FeedChannel, FeedMessageCreateInternal
from ..feed.resolution import resolve_feed_message
from ..logger import logging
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
    channel: FeedChannel,
    follow_up_queue: ArqRedis | None,
) -> PickOutcome:
    """Only today's briefing can be answered (directions for a past day are stale), only with
    an option it actually showed, and only once. A tap passes `follow_up_queue` and gets its
    follow-up from its own job; a typed pick passes None — its follow-up is the chat reply
    (`apply_typed_pick`)."""
    if briefing["briefing_date"] != local_now_for(user, datetime.now(UTC)).date():
        return "not_today"
    if option_id is not None and option_id not in {o["id"] for o in briefing["options"] or []}:
        return "invalid_option"

    accepted = await resolve_feed_message(
        db, briefing["id"], user["id"], option_id=option_id, text=text, channel=channel
    )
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
    reply_text: str,
    channel: FeedChannel,
) -> PickOutcome:
    """A typed reply the chat step recognised as a pick: saved in the user's own words, and the
    chat reply (already on its way to the user through the normal chat path) is stored as the
    follow-up. The future in-app send-message endpoint calls exactly this after its own
    `generate_conversation_reply`.

    Known edge: if a tap won the race (`already_answered`), the reply may refer to a different
    choice than the one stored. Rare and harmless; logged."""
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
        return outcome

    await crud_feed_messages.create(
        db=db,
        object=FeedMessageCreateInternal(
            user_id=user["id"],
            role="assistant",
            type="text",
            channel=channel,
            content=reply_text,
            reply_to_id=briefing["id"],
        ),
    )
    return outcome


async def save_follow_up(db: AsyncSession, briefing: Mapping[str, Any], text: str) -> None:
    """The follow-up row (threaded to the briefing) plus its copy in `conversation_message`,
    in one transaction — it's an ordinary chat turn the user just read, so the next chat reply
    should see it in recent history."""
    channel = briefing["resolved_channel"]
    await crud_feed_messages.create(
        db=db,
        object=FeedMessageCreateInternal(
            user_id=briefing["user_id"],
            role="assistant",
            type="text",
            channel=channel,
            content=text,
            reply_to_id=briefing["id"],
        ),
        commit=False,
    )
    await crud_conversation_messages.create(
        db=db,
        object=ConversationMessageCreate(user_id=briefing["user_id"], role="assistant", channel=channel, content=text),
        commit=False,
    )
    await db.commit()
