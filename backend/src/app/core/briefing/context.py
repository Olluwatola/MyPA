"""Today's briefing, and how the chat reply step sees it.

The briefing is NOT copied into `conversation_message`: the chat step only reads the last 10
turns, so a copy would drop out of view after a few messages, and only the feed row has the
option ids and the answered/unanswered state. The chat step reads it from here instead and
gets it as a system message (decisions-log.md 2026-10-07)."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...models.feed_message import FeedMessage
from ...schemas.feed_message import FeedMessageRead
from .schedule import local_now_for, user_zone

_CHANNEL_LABEL = {"telegram": "on Telegram", "in_app": "in the app"}


async def load_todays_briefing(db: AsyncSession, user: Mapping[str, Any], now_utc: datetime) -> dict[str, Any] | None:
    """The newest briefing whose `briefing_date` is the user's local today (partial index
    `ix_feed_message_user_id_briefing_date`), as a `FeedMessageRead`-shaped dict."""
    today = local_now_for(user, now_utc).date()
    stmt = (
        select(FeedMessage)
        .where(FeedMessage.user_id == user["id"], FeedMessage.type == "briefing", FeedMessage.briefing_date == today)
        .order_by(FeedMessage.seq.desc())
        .limit(1)
    )
    row = (await db.execute(stmt)).scalars().first()
    if row is None:
        return None
    return FeedMessageRead.model_validate(row, from_attributes=True).model_dump()


def option_label(briefing: Mapping[str, Any], option_id: str | None) -> str | None:
    for option in briefing["options"] or []:
        if option["id"] == option_id:
            label: str = option["label"]
            return label
    return None


def format_briefing_for_chat(briefing: Mapping[str, Any], user: Mapping[str, Any]) -> str:
    zone = user_zone(user["timezone"])
    lines = [f"Today's morning briefing (sent {briefing['created_at'].astimezone(zone):%H:%M}):"]
    payload = briefing["payload"] or {}
    if payload.get("what_changed"):
        lines.append("What changed: " + " / ".join(payload["what_changed"]))
    options = briefing["options"] or []
    if options:
        lines.append("Directions:")
        lines += [f"[{o['id']}] {o['label']} — {o['detail']}" for o in options]

    if briefing["resolved_at"] is None:
        lines.append("Status: waiting for the user's choice." if options else "Status: no directions to choose from.")
    else:
        channel = _CHANNEL_LABEL.get(briefing["resolved_channel"], "")
        label = option_label(briefing, briefing["resolved_option_id"])
        choice = f"[{briefing['resolved_option_id']}] {label}" if label else "their own plan"
        words = f' ("{briefing["resolved_text"]}")' if briefing["resolved_text"] else ""
        lines.append(f"Status: the user picked {choice} {channel}{words}.")
    return "\n".join(lines)
