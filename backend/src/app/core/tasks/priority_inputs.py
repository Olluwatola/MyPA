"""Everything the contextual task-field guess needs to prioritise ONE task, gathered in code
first — same no-tool-calling discipline as the briefing (decisions-log.md 2026-09-23). Every list
is capped and the read transaction is committed before the LLM call, so it doesn't sit "idle in
transaction" through the model round-trip (same rule as gather_briefing_inputs).

The deadline pile, that-day's calendar load and goal activity are the briefing's own gatherers,
imported wholesale (they're pure reads); the one new read is "how this user has rated before" — their
own sticky-flagged tasks.
"""

import uuid as uuid_pkg
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...models.task import Task
from ...schemas.message import CalendarEventSnapshot
from ..briefing.inputs import CalendarStatus, _load_goal_activity, _load_open_tasks, _load_todays_calendar
from ..briefing.schedule import user_zone
from ..config import settings
from ..goals.context import load_open_goals
from ..llm.context import load_preferences
from ..logger import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TaskPriorityInputs:
    preferences: list[str]
    past_ratings: list[dict[str, Any]]  # the user's own sticky-flagged tasks: title + the value(s) they chose
    goal_activity: list[dict[str, Any]]
    open_tasks: list[dict[str, Any]]  # the rest of the open pile the new task's urgency is relative to
    open_tasks_not_shown: int
    calendar_status: CalendarStatus | None  # None = not read (the task has no due date)
    calendar: list[CalendarEventSnapshot]


async def _load_past_ratings(
    db: AsyncSession, user_id: uuid_pkg.UUID, exclude_task_id: uuid_pkg.UUID
) -> list[dict[str, Any]]:
    """The user's own sticky-flagged tasks — the record of how they rate — newest first. Each row
    keeps only the field(s) the user actually set by hand; the task being rated is excluded."""
    cap = settings.TASK_FIELD_GUESS_MAX_RATING_SAMPLES
    stmt = (
        select(
            Task.title,
            Task.urgency,
            Task.effort_level,
            Task.urgency_manually_set,
            Task.effort_level_manually_set,
        )
        .where(
            Task.user_id == user_id,
            Task.is_deleted.is_(False),
            Task.id != exclude_task_id,
            or_(Task.urgency_manually_set.is_(True), Task.effort_level_manually_set.is_(True)),
        )
        .order_by(Task.updated_at.desc())
        .limit(cap)
    )
    rows = [dict(row) for row in (await db.execute(stmt)).mappings().all()]
    if len(rows) >= cap:
        logger.warning(f"Task-field guess for user {user_id}: past ratings hit the {cap}-row cap; older left out.")
    return [
        {
            "title": row["title"],
            "urgency": row["urgency"] if row["urgency_manually_set"] else None,
            "effort_level": row["effort_level"] if row["effort_level_manually_set"] else None,
        }
        for row in rows
    ]


async def gather_task_priority_inputs(
    db: AsyncSession, user: Mapping[str, Any], task: Mapping[str, Any]
) -> TaskPriorityInputs:
    """Reads only. Ends with a commit (see module docstring). Calendar is read only when the task
    has a due date — for the pile relative to that day — otherwise there's no day to pay a Google
    call for and it's skipped."""
    user_id: uuid_pkg.UUID = user["id"]
    now_utc = datetime.now(UTC)

    preferences = await load_preferences(db, user_id)
    past_ratings = await _load_past_ratings(db, user_id, task["id"])
    open_goals = await load_open_goals(db, user_id)
    goal_activity = await _load_goal_activity(db, user_id, open_goals, now_utc)
    open_tasks, open_tasks_not_shown = await _load_open_tasks(
        db, user_id, {g["id"]: g["title"] for g in open_goals}
    )
    open_tasks = [row for row in open_tasks if row["id"] != task["id"]]  # the pile is everything *else*

    if task["due_date"]:
        zone = user_zone(user["timezone"])
        due_local = datetime.combine(task["due_date"], time(12), tzinfo=zone)
        calendar_status, calendar = await _load_todays_calendar(db, user_id, due_local)
    else:
        calendar_status, calendar = None, []

    await db.commit()

    return TaskPriorityInputs(
        preferences=preferences,
        past_ratings=past_ratings,
        goal_activity=goal_activity,
        open_tasks=open_tasks,
        open_tasks_not_shown=open_tasks_not_shown,
        calendar_status=calendar_status,
        calendar=calendar,
    )
