"""Everything the briefing's one LLM call needs, gathered in code first (decisions-log.md
2026-09-23: no tool-calling agent). Every list is capped (`BriefingSettings`) and a capped
query logs a warning, like 1.8/1.9.

"Done since …" uses `updated_at` as the stand-in for a completion time (there's no
`completed_at`; the same accepted shortcut as 1.8's dedup), so a later edit to a done item
moves it too.
"""

import uuid as uuid_pkg
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_integration_connections import crud_integration_connections
from ...models.goal import Goal
from ...models.memory_extraction_record import MemoryExtractionRecord
from ...models.task import Task
from ...schemas.message import CalendarEventSnapshot
from ..config import settings
from ..goals.context import load_open_goals
from ..integrations.google_calendar import calendar_list_events, capped_title
from ..integrations.token_refresh import get_valid_access_token
from ..logger import logging
from .schedule import local_day_start_utc, local_now_for

logger = logging.getLogger(__name__)

# The user knows what they said in chat, so conversation records aren't "what changed".
CHANGE_SOURCE_TYPES = ("email", "calendar", "notion")

CalendarStatus = Literal["ok", "not_connected", "failed"]


@dataclass(frozen=True)
class BriefingInputs:
    local_now: datetime  # in the user's zone
    changes_since: datetime
    change_records: list[dict[str, Any]]
    tasks_created: list[dict[str, Any]]
    tasks_done: list[dict[str, Any]]
    goals_created: list[dict[str, Any]]
    goals_done: list[dict[str, Any]]
    calendar_status: CalendarStatus
    calendar: list[CalendarEventSnapshot]
    open_tasks: list[dict[str, Any]]
    open_tasks_not_shown: int
    goal_activity: list[dict[str, Any]]


def is_empty_day(inputs: BriefingInputs) -> bool:
    """Nothing at all to talk about (usually a brand-new user) — the briefing is then a fixed
    short text with no LLM call (1.10 plan, Q10)."""
    return not any(
        (
            inputs.change_records,
            inputs.tasks_created,
            inputs.tasks_done,
            inputs.goals_created,
            inputs.goals_done,
            inputs.calendar,
            inputs.open_tasks,
            inputs.goal_activity,
        )
    )


def change_window_start(user: Mapping[str, Any], now_utc: datetime) -> datetime:
    """Since the last briefing, but never more than BRIEFING_MAX_LOOKBACK_DAYS back; the first
    briefing looks back BRIEFING_FIRST_LOOKBACK_HOURS."""
    last_sent: datetime | None = user["last_briefing_sent_at"]
    if last_sent is None:
        return now_utc - timedelta(hours=settings.BRIEFING_FIRST_LOOKBACK_HOURS)
    return max(last_sent, now_utc - timedelta(days=settings.BRIEFING_MAX_LOOKBACK_DAYS))


def _warn_if_capped(rows: list[Any], cap: int, what: str, user_id: uuid_pkg.UUID) -> None:
    if len(rows) >= cap:
        logger.warning(f"Briefing for user {user_id}: {what} hit the {cap}-row cap; older rows were left out.")


async def _rows(db: AsyncSession, stmt: Any) -> list[dict[str, Any]]:
    result = await db.execute(stmt)
    return [dict(row) for row in result.mappings().all()]


async def _load_change_records(db: AsyncSession, user_id: uuid_pkg.UUID, since: datetime) -> list[dict[str, Any]]:
    cap = settings.BRIEFING_MAX_CHANGE_RECORDS
    rows = await _rows(
        db,
        select(MemoryExtractionRecord.source_type, MemoryExtractionRecord.summary, MemoryExtractionRecord.created_at)
        .where(
            MemoryExtractionRecord.user_id == user_id,
            MemoryExtractionRecord.created_at >= since,
            MemoryExtractionRecord.source_type.in_(CHANGE_SOURCE_TYPES),
        )
        .order_by(MemoryExtractionRecord.created_at.desc())
        .limit(cap),
    )
    _warn_if_capped(rows, cap, "change records", user_id)
    max_chars = settings.BRIEFING_SUMMARY_MAX_CHARS
    for row in rows:
        if len(row["summary"]) > max_chars:
            row["summary"] = row["summary"][: max_chars - 1].rstrip() + "…"
    return rows


async def _load_changed_items(
    db: AsyncSession, model: type[Task] | type[Goal], user_id: uuid_pkg.UUID, since: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(created since, done since) — never deleted ones."""
    cap = settings.BRIEFING_MAX_CHANGED_ITEMS
    base = select(model.id, model.title, model.source).where(model.user_id == user_id, model.is_deleted.is_(False))
    created = await _rows(db, base.where(model.created_at >= since).order_by(model.created_at.desc()).limit(cap))
    done = await _rows(
        db,
        base.where(model.status == "done", model.updated_at >= since).order_by(model.updated_at.desc()).limit(cap),
    )
    _warn_if_capped(created, cap, f"new {model.__tablename__}", user_id)
    _warn_if_capped(done, cap, f"done {model.__tablename__}", user_id)
    return created, done


def _event_snapshot(event: dict[str, Any], local_now: datetime) -> CalendarEventSnapshot:
    start = event.get("start", {})
    end = event.get("end", {})
    title = capped_title(event) or "(no title)"
    event_id = event.get("id")
    if not start.get("dateTime"):
        return CalendarEventSnapshot(title=title, all_day=True, id=event_id)
    zone = local_now.tzinfo
    return CalendarEventSnapshot(
        title=title,
        start=datetime.fromisoformat(start["dateTime"]).astimezone(zone),
        end=datetime.fromisoformat(end["dateTime"]).astimezone(zone) if end.get("dateTime") else None,
        id=event_id,
    )


async def _load_todays_calendar(
    db: AsyncSession, user_id: uuid_pkg.UUID, local_now: datetime
) -> tuple[CalendarStatus, list[CalendarEventSnapshot]]:
    """Read live from Google for the user's local day (decided 2026-10-07: stored calendar
    summaries have no usable times). Any failure → "failed", and the briefing goes on."""
    connection = await crud_integration_connections.get(
        db=db, user_id=user_id, type="calendar", provider="google", revoked_at=None
    )
    if not connection:
        return "not_connected", []

    day_start = local_day_start_utc(local_now)
    next_day = local_day_start_utc(local_now + timedelta(days=1))
    try:
        access_token = await get_valid_access_token(db, connection)
        events = await calendar_list_events(access_token, day_start, next_day)
    except Exception:
        logger.exception(f"Briefing for user {user_id}: today's calendar couldn't be read; continuing without it.")
        return "failed", []

    cap = settings.BRIEFING_MAX_CALENDAR_EVENTS
    _warn_if_capped(events, cap, "calendar events", user_id)
    return "ok", [_event_snapshot(event, local_now) for event in events[:cap]]


async def _load_open_tasks(
    db: AsyncSession, user_id: uuid_pkg.UUID, goal_titles: dict[uuid_pkg.UUID, str]
) -> tuple[list[dict[str, Any]], int]:
    """Overdue first, then by due date, no date last, then newest — plus how many weren't
    shown. A task under a goal that isn't open simply shows no goal."""
    cap = settings.BRIEFING_MAX_OPEN_TASKS
    where = (Task.user_id == user_id, Task.status == "open", Task.is_deleted.is_(False))
    rows = await _rows(
        db,
        select(Task.id, Task.title, Task.due_date, Task.urgency, Task.effort_level, Task.source, Task.goal_id)
        .where(*where)
        .order_by(Task.due_date.asc().nulls_last(), Task.created_at.desc())
        .limit(cap),
    )
    not_shown = 0
    if len(rows) >= cap:
        total = (await db.execute(select(func.count()).select_from(Task).where(*where))).scalar_one()
        not_shown = total - len(rows)
    for row in rows:
        row["goal_title"] = goal_titles.get(row.pop("goal_id"))
    return rows, not_shown


async def _load_goal_activity(
    db: AsyncSession, user_id: uuid_pkg.UUID, goals: list[dict[str, Any]], now_utc: datetime
) -> list[dict[str, Any]]:
    """For each open goal: tasks done in the last BRIEFING_GOAL_ACTIVITY_DAYS, open tasks left,
    and days since the last activity on the goal or any of its tasks — one grouped query."""
    if not goals:
        return []
    since = now_utc - timedelta(days=settings.BRIEFING_GOAL_ACTIVITY_DAYS)
    stmt = (
        select(
            Task.goal_id,
            func.count().filter(and_(Task.status == "done", Task.updated_at >= since)).label("done_recent"),
            func.count().filter(Task.status == "open").label("open_count"),
            func.max(func.coalesce(Task.updated_at, Task.created_at)).label("last_task_activity"),
        )
        .where(Task.user_id == user_id, Task.is_deleted.is_(False), Task.goal_id.in_([g["id"] for g in goals]))
        .group_by(Task.goal_id)
    )
    by_goal = {row["goal_id"]: row for row in await _rows(db, stmt)}

    activity = []
    for goal in goals:
        stats = by_goal.get(goal["id"], {})
        moments = [m for m in (stats.get("last_task_activity"), goal["updated_at"], goal["created_at"]) if m]
        activity.append(
            {
                "id": goal["id"],
                "title": goal["title"],
                "horizon": goal["horizon"],
                "done_recent": stats.get("done_recent", 0),
                "open_count": stats.get("open_count", 0),
                "days_since_activity": (now_utc - max(moments)).days,
            }
        )
    return activity


async def gather_briefing_inputs(db: AsyncSession, user: Mapping[str, Any], now_utc: datetime) -> BriefingInputs:
    """Reads only. Ends with a commit so the read transaction doesn't stay open ("idle in
    transaction") through the LLM call that follows."""
    user_id: uuid_pkg.UUID = user["id"]
    local_now = local_now_for(user, now_utc)
    since = change_window_start(user, now_utc)

    change_records = await _load_change_records(db, user_id, since)
    tasks_created, tasks_done = await _load_changed_items(db, Task, user_id, since)
    goals_created, goals_done = await _load_changed_items(db, Goal, user_id, since)
    calendar_status, calendar = await _load_todays_calendar(db, user_id, local_now)
    open_goals = await load_open_goals(db, user_id)
    open_tasks, open_tasks_not_shown = await _load_open_tasks(db, user_id, {g["id"]: g["title"] for g in open_goals})
    goal_activity = await _load_goal_activity(db, user_id, open_goals, now_utc)
    await db.commit()

    return BriefingInputs(
        local_now=local_now,
        changes_since=since.astimezone(UTC),
        change_records=change_records,
        tasks_created=tasks_created,
        tasks_done=tasks_done,
        goals_created=goals_created,
        goals_done=goals_done,
        calendar_status=calendar_status,
        calendar=calendar,
        open_tasks=open_tasks,
        open_tasks_not_shown=open_tasks_not_shown,
        goal_activity=goal_activity,
    )
