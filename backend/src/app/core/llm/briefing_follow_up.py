"""The one short, focused next step after a TAPPED briefing pick (Telegram button or in-app
pill). A typed pick doesn't come here: its follow-up is the chat reply itself
(core/llm/conversation.py), so there's no extra call.

Tier: `medium`, the same as chat replies — one or two sentences, `high` would be overkill.
Plain text, no schema. Grounded only in what the briefing stored (directions + the calendar
snapshot), so it never calls Google again.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from . import service
from .provider import LlmMessage

FOLLOW_UP_MAX_TOKENS = 200

SYSTEM_PROMPT = (
    "The user just chose how to approach their day from this morning's briefing. Reply with ONE short, "
    "focused next step (one or two sentences): what to start with right now, using exact times from "
    "today's calendar where useful. Warm and brief. Don't repeat the whole briefing, don't ask a question, "
    "and don't invent tasks or meetings."
)


def _calendar_lines(payload: Mapping[str, Any], zone: ZoneInfo) -> list[str]:
    lines = []
    for event in payload.get("calendar") or []:
        if event.get("all_day") or not event.get("start"):
            lines.append(f"- All day: {event['title']}")
        else:
            start = datetime.fromisoformat(str(event["start"])).astimezone(zone)
            lines.append(f"- {start:%H:%M} {event['title']}")
    return lines


def format_follow_up_prompt(briefing: Mapping[str, Any], zone: ZoneInfo, now_utc: datetime) -> str:
    options = briefing["options"] or []
    picked = next((o for o in options if o["id"] == briefing["resolved_option_id"]), None)
    lines = ["This morning's directions:"]
    lines += [f"{o['id']}. {o['label']} — {o['detail']}" for o in options]
    if picked:
        lines.append(f"\nThe user picked: {picked['id']}. {picked['label']} — {picked['detail']}")
    if briefing["resolved_text"]:
        lines.append(f"In their own words: {briefing['resolved_text']}")

    calendar = _calendar_lines(briefing["payload"] or {}, zone)
    lines.append("\nToday's calendar:")
    lines += calendar or ["- nothing scheduled (or not available)"]
    lines.append(f"\nIt is now {now_utc.astimezone(zone):%H:%M} for the user.")
    return "\n".join(lines)


async def call_briefing_follow_up_llm(briefing: Mapping[str, Any], zone: ZoneInfo, now_utc: datetime) -> str:
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    result = await service.llm_service.complete(
        tier="medium",
        messages=[
            LlmMessage(role="system", content=SYSTEM_PROMPT),
            LlmMessage(role="user", content=format_follow_up_prompt(briefing, zone, now_utc)),
        ],
        max_tokens=FOLLOW_UP_MAX_TOKENS,
    )
    return result.text.strip()
