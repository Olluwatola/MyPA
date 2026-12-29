from datetime import datetime, time
from zoneinfo import ZoneInfo

from src.app.core.llm.agent_tools import _create_task_label, _free_time
from src.app.core.telegram.client import MAX_MESSAGE_CHARS, split_message
from src.app.core.telegram.jobs import PROCESSING_LOCK_TTL_SECONDS, PROCESSING_MAX_TRIES, PROCESSING_RETRY_SECONDS


def test_long_reply_is_split_without_losing_text() -> None:
    text = "\n".join(f"{n}. a task title" for n in range(600))
    parts = split_message(text)
    assert len(parts) > 1
    assert all(len(p) <= MAX_MESSAGE_CHARS for p in parts)
    assert "\n".join(parts) == text
    assert split_message("x" * 9000) == ["x" * 4000, "x" * 4000, "x" * 1000]
    assert split_message("hi") == ["hi"]


def test_a_waiting_message_outlasts_the_longest_turn() -> None:
    assert PROCESSING_MAX_TRIES * PROCESSING_RETRY_SECONDS > PROCESSING_LOCK_TTL_SECONDS >= 600


def test_free_time_never_offers_sleeping_hours() -> None:
    zone = ZoneInfo("Africa/Lagos")
    user = {
        "awake_start": time(7), "awake_end": time(22), "work_start": time(9), "work_end": time(17),
        "work_days": [0, 1, 2, 3, 4], "timezone": "Africa/Lagos",
    }
    day = lambda h, m=0: datetime(2026, 12, 30, h, m, tzinfo=zone)  # noqa: E731 - a Wednesday
    events = [
        {"start": {"dateTime": day(a, b).isoformat()}, "end": {"dateTime": day(c, d).isoformat()}}
        for a, b, c, d in ((7, 0, 9, 0), (12, 0, 20, 0), (20, 30, 22, 0))
    ]
    out = _free_time(user, events, day(0), day(23, 59))
    assert "Awake and off work: Wed 30 Dec 20:00-20:30\n" in out
    assert out.endswith("work hours included: Wed 30 Dec 09:00-12:00, Wed 30 Dec 20:00-20:30")


def test_create_question_names_the_due_date() -> None:
    label = _create_task_label({"title": "Pay rent", "due_date": "2027-01-01"})
    assert label == "Create task “Pay rent”, due Fri 01 Jan 2027?"
    assert _create_task_label({"title": "Pay rent"}) == "Create task “Pay rent”?"
