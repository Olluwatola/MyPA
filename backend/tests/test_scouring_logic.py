"""Unit tests for the pure scouring logic (Feature 1.12, slice 1): free-time gap finding
(core/scouring/gaps.py) and effort bucketing (core/scouring/candidates.py)."""

from datetime import UTC, datetime

from uuid6 import uuid7

from src.app.core.scouring.candidates import AMBIENT_POOL, bucket_candidates
from src.app.core.scouring.gaps import free_time_gaps

WINDOW_START = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
WINDOW_END = datetime(2026, 12, 2, 17, 0, tzinfo=UTC)


def _event(start: str | None, end: str | None, all_day: bool = False) -> dict:
    if all_day:
        return {"start": {"date": "2026-12-02"}, "end": {"date": "2026-12-03"}}
    return {"start": {"dateTime": start}, "end": {"dateTime": end}}


class TestFreeTimeGaps:
    def test_no_events_is_one_big_gap(self):
        assert free_time_gaps([], WINDOW_START, WINDOW_END, 30) == [(WINDOW_START, WINDOW_END)]

    def test_a_lunch_block_splits_the_window_into_two_gaps(self):
        events = [_event("2026-12-02T12:00:00+00:00", "2026-12-02T13:00:00+00:00")]
        gaps = free_time_gaps(events, WINDOW_START, WINDOW_END, 30)
        assert gaps == [
            (WINDOW_START, datetime(2026, 12, 2, 12, 0, tzinfo=UTC)),
            (datetime(2026, 12, 2, 13, 0, tzinfo=UTC), WINDOW_END),
        ]

    def test_back_to_back_events_leave_no_gap_between_them(self):
        events = [
            _event("2026-12-02T09:00:00+00:00", "2026-12-02T12:00:00+00:00"),
            _event("2026-12-02T12:00:00+00:00", "2026-12-02T17:00:00+00:00"),
        ]
        assert free_time_gaps(events, WINDOW_START, WINDOW_END, 30) == []

    def test_overlapping_events_are_merged(self):
        events = [
            _event("2026-12-02T10:00:00+00:00", "2026-12-02T12:00:00+00:00"),
            _event("2026-12-02T11:00:00+00:00", "2026-12-02T13:00:00+00:00"),
        ]
        gaps = free_time_gaps(events, WINDOW_START, WINDOW_END, 30)
        assert gaps == [
            (WINDOW_START, datetime(2026, 12, 2, 10, 0, tzinfo=UTC)),
            (datetime(2026, 12, 2, 13, 0, tzinfo=UTC), WINDOW_END),
        ]

    def test_all_day_events_are_ignored(self):
        assert free_time_gaps([_event(None, None, all_day=True)], WINDOW_START, WINDOW_END, 30) == [
            (WINDOW_START, WINDOW_END)
        ]

    def test_gaps_below_the_threshold_are_dropped(self):
        # A 20-min slit between two meetings is under the 30-min floor.
        events = [
            _event("2026-12-02T09:00:00+00:00", "2026-12-02T12:00:00+00:00"),
            _event("2026-12-02T12:20:00+00:00", "2026-12-02T17:00:00+00:00"),
        ]
        assert free_time_gaps(events, WINDOW_START, WINDOW_END, 30) == []

    def test_an_event_starting_before_the_window_is_clamped(self):
        events = [_event("2026-12-02T08:00:00+00:00", "2026-12-02T10:00:00+00:00")]
        gaps = free_time_gaps(events, WINDOW_START, WINDOW_END, 30)
        assert gaps == [(datetime(2026, 12, 2, 10, 0, tzinfo=UTC), WINDOW_END)]


def _task(effort: str | None, urgency: str = "medium") -> dict:
    return {"id": uuid7(), "title": f"{effort}-{urgency}", "effort_level": effort, "urgency": urgency}


class TestBucketCandidates:
    def test_one_task_per_effort_bucket(self):
        tasks = [_task("deep_focus"), _task("light_focus"), _task("passive")]
        buckets = bucket_candidates(tasks)
        assert buckets["deep"]["effort_level"] == "deep_focus"
        assert buckets["light"]["effort_level"] == "light_focus"
        assert buckets["ambient"]["effort_level"] == "passive"

    def test_higher_urgency_wins_the_bucket(self):
        tasks = [_task("deep_focus", "low"), _task("deep_focus", "high"), _task("deep_focus", "medium")]
        assert bucket_candidates(tasks)["deep"]["urgency"] == "high"

    def test_empty_ambient_bucket_is_none_so_the_caller_uses_the_pool(self):
        buckets = bucket_candidates([_task("deep_focus")])
        assert buckets["ambient"] is None
        assert len(AMBIENT_POOL) > 0

    def test_tasks_with_no_effort_level_are_ignored(self):
        assert bucket_candidates([_task(None)]) == {"deep": None, "light": None, "ambient": None}
