"""Time-zone maths for the morning briefing — used by the scheduling cron, the briefing job,
the briefing routes and the chat reply step.

A user is due when the briefing is on, their LOCAL wall-clock time is at or past
`briefing_time`, and nothing was sent since the start of their CURRENT local day
(decisions-log.md 2026-10-07). Comparing on the local wall clock is what makes DST work: on the
day clocks jump 02:00 -> 03:00, a 02:30 briefing goes out at 03:00; on the day 01:30 happens
twice, the first one sends and the second finds it already sent. "Since the start of the
current local day", checked in the user's present zone, also keeps a time-zone change from
producing a second briefing on the same local date. A missed briefing catches up any time
before local midnight, never the next day.
"""

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..logger import logging

logger = logging.getLogger(__name__)


def user_zone(tz_name: str) -> ZoneInfo:
    """The user's zone, or UTC (with a warning) for a bad stored value — `users.timezone` was
    never validated before Feature 1.10, so old rows may hold anything."""
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning(f"Unknown stored time zone {tz_name!r}; using UTC.")
        return ZoneInfo("UTC")


def local_day_start_utc(local_now: datetime) -> datetime:
    """The UTC instant the user's current local day began. Correct on 23- and 25-hour days;
    where midnight itself is skipped, this is the first real instant of the day."""
    return datetime.combine(local_now.date(), time(0), tzinfo=local_now.tzinfo).astimezone(UTC)


def sent_today(last_sent_at: datetime | None, local_now: datetime) -> bool:
    return last_sent_at is not None and last_sent_at >= local_day_start_utc(local_now)


def local_now_for(user: Mapping[str, Any], now_utc: datetime) -> datetime:
    return now_utc.astimezone(user_zone(user["timezone"]))


def format_moment(moment: datetime) -> str:
    """"Thursday 31 December 2026, 23:30". Full names: the redactor never masks them."""
    return f"{moment:%A} {moment.day} {moment:%B %Y, %H:%M}"


TODAY_PREFIX = "Today is "


def today_line(user: Mapping[str, Any], now_utc: datetime) -> str:
    """The date line every prompt that reasons about time carries (1.18)."""
    return f"{TODAY_PREFIX}{format_moment(local_now_for(user, now_utc))}, the user's time zone ({user['timezone']})."


def is_briefing_due(user: Mapping[str, Any], now_utc: datetime) -> bool:
    if not user["briefing_enabled"]:
        return False
    local_now = local_now_for(user, now_utc)
    if local_now.time() < user["briefing_time"]:
        return False
    return not sent_today(user["last_briefing_sent_at"], local_now)


def next_briefing_at(user: Mapping[str, Any], now_utc: datetime) -> datetime | None:
    """UTC instant of the next scheduled briefing (the cron sends it within 5 minutes after),
    or None when the briefing is off. If today's time has passed but nothing was sent yet,
    the answer is "now" — the catch-up is due."""
    if not user["briefing_enabled"]:
        return None
    local_now = local_now_for(user, now_utc)
    zone = local_now.tzinfo
    if not sent_today(user["last_briefing_sent_at"], local_now):
        todays = datetime.combine(local_now.date(), user["briefing_time"], tzinfo=zone).astimezone(UTC)
        return max(todays, now_utc)
    tomorrow = local_now.date() + timedelta(days=1)
    return datetime.combine(tomorrow, user["briefing_time"], tzinfo=zone).astimezone(UTC)


def briefing_job_id(user_id: UUID | str, local_date: date, briefing_time: time) -> str:
    """Deterministic ARQ `_job_id`. The time is part of it so a job that ran early and found
    the user's new time hadn't come yet doesn't block the re-enqueue at that time for the
    hour ARQ keeps its result."""
    return f"briefing:{user_id}:{local_date.isoformat()}:{briefing_time.strftime('%H%M')}"
