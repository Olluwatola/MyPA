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

from ...models.conversation import Conversation
from ...models.message import Message
from ...schemas.message import MessageRead
from .schedule import local_now_for, user_zone

_CHANNEL_LABEL = {"telegram": "on Telegram", "in_app": "in the app"}


async def load_todays_briefing(db: AsyncSession, user: Mapping[str, Any], now_utc: datetime) -> dict[str, Any] | None:
    """The newest briefing message in the user's today-dated conversation (the day's
    `daily_briefing` conversation carries `briefing_date`), as a `MessageRead`-shaped dict."""
    today = local_now_for(user, now_utc).date()
    stmt = (
        select(Message)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(
            Message.user_id == user["id"],
            Message.type == "briefing",
            Conversation.kind == "daily_briefing",
            Conversation.briefing_date == today,
        )
        .order_by(Message.seq.desc())
        .limit(1)
    )
    row = (await db.execute(stmt)).scalars().first()
    if row is None:
        return None
    return MessageRead.model_validate(row, from_attributes=True).model_dump()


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
        # what_changed items are {text, source_refs} dicts since 1.10.11 (§3).
        lines.append("What changed: " + " / ".join(item["text"] for item in payload["what_changed"]))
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
