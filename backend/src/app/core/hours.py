"""The user's own hours (1.20): when they're awake and when they're at work, local wall-clock in their
time zone. Pure, no I/O. A range whose end is not after its start runs overnight."""

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from typing import Any

from .briefing.schedule import user_zone

Span = tuple[datetime, datetime]
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _on(day: date, start: time, end: time, user: Mapping[str, Any]) -> Span:
    zone = user_zone(user["timezone"])
    last = day if end > start else day + timedelta(days=1)
    return datetime.combine(day, start, zone), datetime.combine(last, end, zone)


def _days(window_start: datetime, window_end: datetime, user: Mapping[str, Any]) -> list[date]:
    """Every local day whose ranges can touch the window, including the one before (overnight)."""
    zone = user_zone(user["timezone"])
    first = window_start.astimezone(zone).date() - timedelta(days=1)
    return [first + timedelta(days=n) for n in range((window_end.astimezone(zone).date() - first).days + 1)]


def unavailable_spans(user: Mapping[str, Any], window_start: datetime, window_end: datetime) -> list[Span]:
    """Asleep or at work inside the window."""
    days = _days(window_start, window_end, user)
    awake = sorted(_on(day, user["awake_start"], user["awake_end"], user) for day in days)
    asleep: list[Span] = []
    cursor = window_start
    for start, end in awake:
        if start > cursor:
            asleep.append((cursor, min(start, window_end)))
        cursor = max(cursor, end)
    asleep.append((cursor, window_end))
    work = [
        _on(day, user["work_start"], user["work_end"], user) for day in days if day.weekday() in user["work_days"]
    ]
    spans = [(max(start, window_start), min(end, window_end)) for start, end in asleep + work]
    return [(start, end) for start, end in spans if end > start]


def is_available(user: Mapping[str, Any], moment: datetime) -> bool:
    """Awake and not at work."""
    return not unavailable_spans(user, moment, moment + timedelta(seconds=1))


def hours_line(user: Mapping[str, Any]) -> str:
    """For the agent's prompt, so it doesn't propose 3am."""
    days = ", ".join(DAY_NAMES[d] for d in sorted(user["work_days"]))
    work = f"works {user['work_start']:%H:%M}-{user['work_end']:%H:%M} on {days}" if days else "has no set working days"
    return (
        f"The user is awake {user['awake_start']:%H:%M}-{user['awake_end']:%H:%M} and {work}. Propose times for "
        "personal things only when they are awake and off work. A time the user states themselves is their choice: "
        "use it."
    )
