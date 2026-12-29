"""Free-time gap finding for Free-Time Scouring (Feature 1.12). Pure, no I/O: given the user's
calendar events in a window, return the free gaps `(start, end)` of at least `min_minutes`.

Only TIMED events count as busy — all-day events (a `date`, no `dateTime`) carry no usable clock
time, so they're ignored (an all-day "Holiday" shouldn't blank out the whole day). Overlapping and
back-to-back busy spans are merged first, and every span is clamped to the window so an event that
starts before `window_start` or ends after `window_end` only consumes the part inside it.
"""

from datetime import datetime, timedelta
from typing import Any


def _timed_busy_spans(
    events: list[dict[str, Any]],
    window_start: datetime,
    window_end: datetime,
    blocked: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    spans: list[tuple[datetime, datetime]] = list(blocked)
    for event in events:
        start = event.get("start", {}).get("dateTime")
        end = event.get("end", {}).get("dateTime")
        if not start or not end:  # all-day (date only) or malformed → not a timed busy span
            continue
        span_start = max(datetime.fromisoformat(start), window_start)
        span_end = min(datetime.fromisoformat(end), window_end)
        if span_end > span_start:
            spans.append((span_start, span_end))
    spans.sort()

    merged: list[tuple[datetime, datetime]] = []
    for span_start, span_end in spans:
        if merged and span_start <= merged[-1][1]:  # overlaps or touches the previous span
            merged[-1] = (merged[-1][0], max(merged[-1][1], span_end))
        else:
            merged.append((span_start, span_end))
    return merged


def free_time_gaps(
    events: list[dict[str, Any]],
    window_start: datetime,
    window_end: datetime,
    min_minutes: int,
    blocked: list[tuple[datetime, datetime]] | None = None,
) -> list[tuple[datetime, datetime]]:
    """The free gaps in `[window_start, window_end]` of at least `min_minutes`, earliest first.
    `blocked` is time that isn't free for other reasons (asleep, at work)."""
    busy = _timed_busy_spans(events, window_start, window_end, blocked or [])
    min_gap = timedelta(minutes=min_minutes)
    gaps: list[tuple[datetime, datetime]] = []
    cursor = window_start
    for span_start, span_end in busy:
        if span_start - cursor >= min_gap:
            gaps.append((cursor, span_start))
        cursor = max(cursor, span_end)
    if window_end - cursor >= min_gap:
        gaps.append((cursor, window_end))
    return gaps
