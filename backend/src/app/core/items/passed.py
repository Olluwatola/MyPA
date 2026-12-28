"""A task made from a calendar event stops mattering once its day has passed (1.20): close it as
"passed" (soft delete, so "bring it back" works), instead of showing it overdue for good."""

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select

from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...crud.crud_tasks import crud_tasks
from ...models.task import Task
from ...models.user import User
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ..briefing.schedule import user_zone
from ..db.database import local_session
from ..logger import logging

logger = logging.getLogger(__name__)


def has_passed(due: date | None, origin: dict[str, Any] | None, timezone: str, now: datetime) -> bool:
    """Its due date, or the event's day if it has none, is before the user's today."""
    zone = user_zone(timezone)
    occurred = (origin or {}).get("occurred_at")
    if due is None and occurred:
        moment = datetime.fromisoformat(occurred)
        due = moment.astimezone(zone).date() if moment.tzinfo else moment.date()
    return due is not None and due < now.astimezone(zone).date()


async def close_passed_tasks(ctx: dict[str, Any]) -> None:
    """Cron, hourly. A task already closed once is left alone, so restoring it sticks."""
    now = datetime.now(UTC)
    async with local_session() as db:
        stmt = (
            select(Task.id, Task.user_id, Task.due_date, Task.origin, User.timezone)
            .join(User, User.id == Task.user_id)
            .where(
                Task.source == "calendar",
                Task.status == "open",
                Task.is_deleted.is_(False),
                Task.closed_reason.is_(None),
            )
        )
        for task_id, user_id, due, origin, timezone in (await db.execute(stmt)).all():
            if not has_passed(due, origin, timezone, now):
                continue
            await crud_tasks.update(db=db, object={"closed_reason": "passed"}, id=task_id, commit=False)
            await crud_tasks.delete(db=db, id=task_id, commit=False)
            await crud_ai_decision_logs.create(
                db=db,
                object=AiDecisionLogCreateInternal(
                    user_id=user_id, conversation_id=None, prompt_version="passed-events@1", steps=0,
                    verified=False, tools=[{"engine": "passed_events", "task_id": str(task_id)}],
                ),
            )
