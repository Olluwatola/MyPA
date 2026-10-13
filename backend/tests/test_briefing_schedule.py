"""Unit tests for core/briefing/schedule.py — required proofs (a) due once the local time
passes and not again that day, (b) a missed briefing catches up later the same local day but
never the next day, and (c) DST and time-zone-change edge cases."""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from uuid6 import uuid7

from src.app.core.briefing.schedule import (
    briefing_job_id,
    is_briefing_due,
    local_day_start_utc,
    next_briefing_at,
    sent_today,
    user_zone,
)

NY = ZoneInfo("America/New_York")
LAGOS = ZoneInfo("Africa/Lagos")


def _user(tz: str = "Africa/Lagos", at: time = time(7, 0), last: datetime | None = None, enabled: bool = True) -> dict:
    return {
        "id": uuid7(),
        "timezone": tz,
        "briefing_time": at,
        "last_briefing_sent_at": last,
        "briefing_enabled": enabled,
    }


def _utc(local: datetime) -> datetime:
    return local.astimezone(UTC)


class TestIsBriefingDue:
    @pytest.mark.parametrize(
        ("local_now", "due"),
        [
            (datetime(2026, 10, 7, 6, 59, tzinfo=LAGOS), False),
            (datetime(2026, 10, 7, 7, 0, tzinfo=LAGOS), True),
            (datetime(2026, 10, 7, 7, 3, tzinfo=LAGOS), True),
        ],
    )
    def test_due_once_local_time_passes(self, local_now, due):
        assert is_briefing_due(_user(), _utc(local_now)) is due

    def test_not_due_again_after_sending_today(self):
        sent = _utc(datetime(2026, 10, 7, 7, 1, tzinfo=LAGOS))
        assert is_briefing_due(_user(last=sent), _utc(datetime(2026, 10, 7, 9, 0, tzinfo=LAGOS))) is False

    def test_due_when_last_sent_yesterday(self):
        sent = _utc(datetime(2026, 10, 6, 7, 1, tzinfo=LAGOS))
        assert is_briefing_due(_user(last=sent), _utc(datetime(2026, 10, 7, 7, 0, tzinfo=LAGOS))) is True

    def test_turned_off_is_never_due(self):
        assert is_briefing_due(_user(enabled=False), _utc(datetime(2026, 10, 7, 9, 0, tzinfo=LAGOS))) is False

    def test_missed_briefing_catches_up_later_the_same_day(self):
        """(b) worker down 07:00-15:00: the 15:05 tick still sends today's briefing."""
        sent_yesterday = _utc(datetime(2026, 10, 6, 7, 0, tzinfo=LAGOS))
        assert is_briefing_due(_user(last=sent_yesterday), _utc(datetime(2026, 10, 7, 15, 5, tzinfo=LAGOS))) is True
        assert is_briefing_due(_user(last=sent_yesterday), _utc(datetime(2026, 10, 7, 23, 55, tzinfo=LAGOS))) is True

    def test_missed_briefing_is_not_sent_the_next_day_before_its_time(self):
        """(b) a briefing missed all of 7 October isn't sent at 00:05 on the 8th."""
        sent_6th = _utc(datetime(2026, 10, 6, 7, 0, tzinfo=LAGOS))
        assert is_briefing_due(_user(last=sent_6th), _utc(datetime(2026, 10, 8, 0, 5, tzinfo=LAGOS))) is False

    def test_spring_forward_missing_hour_is_not_skipped(self):
        """(c) 2026-03-08 NY: clocks jump 02:00 -> 03:00, so 02:30 never happens. At 03:00 it's due."""
        user = _user(tz="America/New_York", at=time(2, 30))
        assert is_briefing_due(user, _utc(datetime(2026, 3, 8, 1, 59, tzinfo=NY))) is False
        assert is_briefing_due(user, _utc(datetime(2026, 3, 8, 3, 0, tzinfo=NY))) is True

    def test_fall_back_repeated_hour_sends_once(self):
        """(c) 2026-11-01 NY: 01:30 happens twice. The first sends; the second finds it sent."""
        first = datetime(2026, 11, 1, 1, 30, tzinfo=NY)  # fold=0
        second = first.replace(fold=1)
        assert _utc(second) > _utc(first)
        user = _user(tz="America/New_York", at=time(1, 30))
        assert is_briefing_due(user, _utc(first)) is True
        user["last_briefing_sent_at"] = _utc(first)
        assert is_briefing_due(user, _utc(second)) is False

    def test_zone_change_east_to_west_same_local_date_no_second(self):
        """(c) briefing at 07:00 Lagos, then the user switches to New York the same day."""
        sent = _utc(datetime(2026, 10, 7, 7, 0, tzinfo=LAGOS))  # 06:00 UTC
        user = _user(tz="America/New_York", last=sent)
        assert is_briefing_due(user, _utc(datetime(2026, 10, 7, 9, 0, tzinfo=NY))) is False

    def test_zone_change_to_honolulu_gets_the_new_local_day(self):
        """(c) the Q6 example: Lagos 7 Oct briefing, then Honolulu's own 7 Oct morning is a new
        local day there, so it's due (why there's no unique index on the date label)."""
        sent = _utc(datetime(2026, 10, 7, 7, 0, tzinfo=LAGOS))  # 06:00 UTC = 6 Oct 20:00 Honolulu
        user = _user(tz="Pacific/Honolulu", last=sent)
        honolulu = ZoneInfo("Pacific/Honolulu")
        assert is_briefing_due(user, _utc(datetime(2026, 10, 6, 21, 0, tzinfo=honolulu))) is False
        assert is_briefing_due(user, _utc(datetime(2026, 10, 7, 7, 0, tzinfo=honolulu))) is True


class TestLocalDayStartUtc:
    def test_dst_days(self):
        assert local_day_start_utc(datetime(2026, 3, 8, 12, 0, tzinfo=NY)) == datetime(2026, 3, 8, 5, 0, tzinfo=UTC)
        assert local_day_start_utc(datetime(2026, 3, 9, 12, 0, tzinfo=NY)) == datetime(2026, 3, 9, 4, 0, tzinfo=UTC)
        assert local_day_start_utc(datetime(2026, 11, 1, 12, 0, tzinfo=NY)) == datetime(2026, 11, 1, 4, 0, tzinfo=UTC)

    def test_sent_today(self):
        local_now = datetime(2026, 10, 7, 9, 0, tzinfo=LAGOS)
        assert sent_today(None, local_now) is False
        assert sent_today(datetime(2026, 10, 6, 23, 0, tzinfo=UTC), local_now) is True  # 00:00 Lagos on the 7th
        assert sent_today(datetime(2026, 10, 6, 22, 59, tzinfo=UTC), local_now) is False


class TestUserZone:
    @pytest.mark.parametrize("bad", ["Mars/Base", "", "../etc"])
    def test_bad_stored_zone_falls_back_to_utc(self, bad):
        assert user_zone(bad) == ZoneInfo("UTC")

    def test_good_zone(self):
        assert user_zone("Africa/Lagos") == LAGOS


class TestNextBriefingAt:
    def test_later_today(self):
        now = _utc(datetime(2026, 10, 7, 6, 0, tzinfo=LAGOS))
        assert next_briefing_at(_user(), now) == _utc(datetime(2026, 10, 7, 7, 0, tzinfo=LAGOS))

    def test_tomorrow_after_sending(self):
        now = _utc(datetime(2026, 10, 7, 9, 0, tzinfo=LAGOS))
        user = _user(last=_utc(datetime(2026, 10, 7, 7, 0, tzinfo=LAGOS)))
        assert next_briefing_at(user, now) == _utc(datetime(2026, 10, 8, 7, 0, tzinfo=LAGOS))

    def test_now_when_catch_up_is_due(self):
        now = _utc(datetime(2026, 10, 7, 15, 0, tzinfo=LAGOS))
        assert next_briefing_at(_user(), now) == now

    def test_off_is_none(self):
        assert next_briefing_at(_user(enabled=False), datetime.now(UTC)) is None

    def test_across_spring_forward(self):
        now = _utc(datetime(2026, 3, 7, 9, 0, tzinfo=NY))
        user = _user(tz="America/New_York", last=_utc(datetime(2026, 3, 7, 7, 0, tzinfo=NY)))
        assert next_briefing_at(user, now) == datetime(2026, 3, 8, 11, 0, tzinfo=UTC)  # 07:00 EDT


class TestBriefingJobId:
    def test_includes_user_date_and_time(self):
        user_id = uuid7()
        assert briefing_job_id(user_id, date(2026, 10, 7), time(7, 30)) == f"briefing:{user_id}:2026-10-07:0730"

    def test_changed_time_gives_a_new_id(self):
        user_id = uuid7()
        assert briefing_job_id(user_id, date(2026, 10, 7), time(7, 0)) != briefing_job_id(
            user_id, date(2026, 10, 7), time(7, 30)
        )
