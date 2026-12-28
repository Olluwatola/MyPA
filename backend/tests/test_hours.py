"""The user's hours and passed calendar tasks (1.20)."""

from datetime import UTC, date, datetime, time, timedelta

from src.app.core.hours import is_available, unavailable_spans
from src.app.core.items.passed import has_passed
from src.app.core.scouring.gaps import free_time_gaps

USER = {
    "timezone": "UTC",
    "awake_start": time(7),
    "awake_end": time(22),
    "work_start": time(9),
    "work_end": time(17),
    "work_days": [0, 1, 2, 3, 4],
}
MONDAY = datetime(2026, 12, 28, tzinfo=UTC)


def at(hour: int, day: int = 0) -> datetime:
    return MONDAY + timedelta(days=day, hours=hour)


def gaps(user: dict, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    return free_time_gaps([], start, end, 30, unavailable_spans(user, start, end))


class TestHours:
    def test_a_working_day_is_free_only_before_and_after_work(self):
        assert gaps(USER, at(0), at(24)) == [(at(7), at(9)), (at(17), at(22))]

    def test_the_night_is_not_one_free_gap(self):
        assert gaps(USER, at(22), at(33)) == [(at(7, 1), at(9, 1))]

    def test_weekend_has_no_work_block(self):
        assert gaps(USER, at(0, 5), at(24, 5)) == [(at(7, 5), at(22, 5))]

    def test_awake_past_midnight(self):
        owl = USER | {"awake_start": time(12), "awake_end": time(2), "work_days": []}
        assert gaps(owl, at(0, 1), at(24, 1)) == [(at(0, 1), at(2, 1)), (at(12, 1), at(24, 1))]

    def test_available_means_awake_and_off_work(self):
        assert is_available(USER, at(18)) and not is_available(USER, at(10)) and not is_available(USER, at(3))


class TestHasPassed:
    NOW = datetime(2026, 12, 28, 23, 30, tzinfo=UTC)

    def test_due_before_the_users_today(self):
        assert has_passed(date(2026, 12, 27), None, "UTC", self.NOW)
        assert not has_passed(date(2026, 12, 28), None, "UTC", self.NOW)
        assert has_passed(date(2026, 12, 28), None, "Africa/Lagos", self.NOW)  # already the 29th there

    def test_event_day_when_there_is_no_due_date(self):
        assert has_passed(None, {"occurred_at": "2026-12-20T10:00:00+00:00"}, "UTC", self.NOW)
        assert not has_passed(None, {"occurred_at": "2027-01-04"}, "UTC", self.NOW)
        assert not has_passed(None, None, "UTC", self.NOW)
