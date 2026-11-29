"""The read tools the agent runs inline (plan §7-read). Every handler wraps existing
CRUD/core — no new business logic — and is scoped to `user_id`. Observations are plain
text the model reads back; a handler returns a short "nothing found" string rather than
raising, so an empty result is a normal observation, not an error.

Write tools (confirm-gated) and the Notion suite land in later slices.
"""

import uuid as uuid_pkg
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_goals import crud_goals
from ...crud.crud_integration_connections import crud_integration_connections
from ...crud.crud_tasks import crud_tasks
from ...schemas.goal import GoalCreateInternal, GoalRead
from ...schemas.task import TaskCreateInternal, TaskRead
from ..goals.context import format_goals_for_chat, load_open_goals
from ..integrations.google_calendar import calendar_list_events, parse_calendar_event
from ..integrations.token_refresh import get_valid_access_token
from ..utils import queue
from .agent import Tool
from .provider import ToolDefinition
from .retrieval import search_similar_memories

TASK_TOOL_LIMIT = 50
CALENDAR_DEFAULT_DAYS = 7
GOAL_STATUSES = ("open", "paused", "done", "dropped")


def _format_task(row: dict[str, Any]) -> str:
    due = f", due {row['due_date'].isoformat()}" if row["due_date"] else ""
    return f"- {row['title']} [{row['status']}, urgency {row['urgency']}{due}]"


async def _search_tasks(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    status = args.get("status") or "open"
    query = (args.get("query") or "").strip().lower()
    filters: dict[str, Any] = {"user_id": user_id, "is_deleted": False}
    if status in ("open", "done"):
        filters["status"] = status
    result = await crud_tasks.get_multi(
        db=db,
        limit=TASK_TOOL_LIMIT,
        schema_to_select=TaskRead,
        return_total_count=False,
        sort_columns="created_at",
        sort_orders="desc",
        **filters,
    )
    rows = list(result["data"])
    if query:
        rows = [
            r
            for r in rows
            if query in r["title"].lower() or (r["description"] and query in r["description"].lower())
        ]
    if not rows:
        return "No matching tasks."
    return "\n".join(_format_task(r) for r in rows)


async def _list_goals(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    goals = await load_open_goals(db, user_id)
    if not goals:
        return "No open goals."
    return format_goals_for_chat(goals)


async def _search_memory(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    query = (args.get("query") or "").strip()
    if not query:
        return "Provide a query to search memory."
    records = await search_similar_memories(db, user_id, query)
    if not records:
        return "No relevant memories found."
    return "\n".join(f"- {r.summary}" for r in records)


def _parse_dt(value: Any, default: datetime) -> datetime:
    if not value:
        return default
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return default
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def _read_calendar(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    connection = await crud_integration_connections.get(
        db=db, user_id=user_id, type="calendar", provider="google", revoked_at=None
    )
    if not connection:
        return "No calendar is connected."
    now = datetime.now(UTC)
    start = _parse_dt(args.get("start"), now)
    end = _parse_dt(args.get("end"), start + timedelta(days=CALENDAR_DEFAULT_DAYS))
    access_token = await get_valid_access_token(db, connection)
    events = await calendar_list_events(access_token, start, end)
    if not events:
        return "No events in that window."
    return "\n".join(f"- {parse_calendar_event(e)}" for e in events)


# ---------------- write tools (confirm-gated; plan §7-write) ----------------
# Each wraps the same CRUD the REST handlers use — no new persistence — and is scoped by
# `user_id`. Items are addressed by a title substring (the model has already seen titles via
# the read tools; task/goal ids are 36 chars a model routinely garbles), so every handler
# resolves to exactly one row or hands the model a disambiguation observation.
#
# Calendar scheduling writes and the Notion write-back are deliberately NOT here: the former
# overlaps 1.12 Scouring's scheduler (share those handlers — plan §7/§10), the latter is part
# of fold #6 (slice 11). Flagged in the decisions-log.


def _match(rows: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    q = query.strip().lower()
    return [r for r in rows if q in r["title"].lower()]


def _resolve_one(rows: list[dict[str, Any]], query: str, noun: str) -> tuple[dict[str, Any] | None, str | None]:
    matches = _match(rows, query)
    if not matches:
        return None, f"No {noun} matches “{query}”."
    if len(matches) > 1:
        titles = ", ".join(f"“{m['title']}”" for m in matches[:5])
        return None, f"Several {noun}s match “{query}”: {titles}. Ask the user which one."
    return matches[0], None


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


async def _enqueue_status_sync(item_type: str, item_id: uuid_pkg.UUID) -> None:
    """Mirror the REST status routes' Notion push. `queue.pool` is set in both the API and the
    worker; it no-ops for a non-Notion user, so this is always safe to fire."""
    if queue.pool is not None:
        await queue.pool.enqueue_job("sync_status_to_notion", item_type, str(item_id))


async def _open_tasks(db: AsyncSession, user_id: uuid_pkg.UUID) -> list[dict[str, Any]]:
    result = await crud_tasks.get_multi(
        db=db, user_id=user_id, is_deleted=False, status="open", limit=TASK_TOOL_LIMIT,
        schema_to_select=TaskRead, return_total_count=False,
    )
    return list(result["data"])  # type: ignore[arg-type]


async def _live_goals(db: AsyncSession, user_id: uuid_pkg.UUID) -> list[dict[str, Any]]:
    result = await crud_goals.get_multi(
        db=db, user_id=user_id, is_deleted=False, limit=TASK_TOOL_LIMIT,
        schema_to_select=GoalRead, return_total_count=False,
    )
    return list(result["data"])  # type: ignore[arg-type]


async def _create_task(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    title = (args.get("title") or "").strip()
    if not title:
        return "A task needs a title."
    urgency = args.get("urgency") if args.get("urgency") in ("low", "medium", "high") else "medium"
    created = await crud_tasks.create(
        db=db,
        object=TaskCreateInternal(
            user_id=user_id,
            source="conversation",
            title=title[:255],
            description=args.get("description"),
            due_date=_parse_date(args.get("due_date")),
            urgency=urgency,  # type: ignore[arg-type]
        ),
        schema_to_select=TaskRead,
    )
    return f"Created task “{created['title']}”."


async def _complete_task(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    query = (args.get("query") or "").strip()
    if not query:
        return "Provide the task to complete."
    task, error = _resolve_one(await _open_tasks(db, user_id), query, "open task")
    if error:
        return error
    assert task is not None
    await crud_tasks.update(db=db, object={"status": "done"}, id=task["id"])
    await _enqueue_status_sync("task", task["id"])
    return f"Marked “{task['title']}” done."


async def _create_goal(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    title = (args.get("title") or "").strip()
    if not title:
        return "A goal needs a title."
    horizon = args.get("horizon") if args.get("horizon") in ("short_term", "long_term") else None
    created = await crud_goals.create(
        db=db,
        object=GoalCreateInternal(
            user_id=user_id,
            source="conversation",
            title=title[:255],
            description=args.get("description"),
            horizon=horizon,  # type: ignore[arg-type]
        ),
        schema_to_select=GoalRead,
    )
    return f"Created goal “{created['title']}”."


async def _update_goal_status(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    query = (args.get("query") or "").strip()
    status = args.get("status")
    if not query:
        return "Provide the goal to update."
    if status not in GOAL_STATUSES:
        return f"Status must be one of: {', '.join(GOAL_STATUSES)}."
    goal, error = _resolve_one(await _live_goals(db, user_id), query, "goal")
    if error:
        return error
    assert goal is not None
    await crud_goals.update(db=db, object={"status": status}, id=goal["id"])
    await _enqueue_status_sync("goal", goal["id"])
    return f"Set goal “{goal['title']}” to {status}."


async def _link_task_to_goal(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    task_query = (args.get("task_query") or "").strip()
    goal_query = (args.get("goal_query") or "").strip()
    if not task_query or not goal_query:
        return "Provide both a task and a goal."
    task, task_error = _resolve_one(await _open_tasks(db, user_id), task_query, "open task")
    if task_error:
        return task_error
    goal, goal_error = _resolve_one(await _live_goals(db, user_id), goal_query, "goal")
    if goal_error:
        return goal_error
    assert task is not None and goal is not None
    await crud_tasks.update(db=db, object={"goal_id": goal["id"], "goal_id_manually_set": True}, id=task["id"])
    return f"Linked “{task['title']}” to goal “{goal['title']}”."


READ_TOOLS: list[Tool] = [
    Tool(
        definition=ToolDefinition(
            name="search_tasks",
            description="Search or list the user's tasks. Optionally filter by a title/description substring.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional case-insensitive substring to match."},
                    "status": {"type": "string", "enum": ["open", "done", "all"], "description": "Default: open."},
                },
            },
        ),
        handler=_search_tasks,
    ),
    Tool(
        definition=ToolDefinition(
            name="list_goals",
            description="List the user's open goals.",
            parameters={"type": "object", "properties": {}},
        ),
        handler=_list_goals,
    ),
    Tool(
        definition=ToolDefinition(
            name="search_memory",
            description="Semantic search over remembered facts about the user (beyond the automatic context).",
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "What to look for."}},
                "required": ["query"],
            },
        ),
        handler=_search_memory,
    ),
    Tool(
        definition=ToolDefinition(
            name="read_calendar",
            description="Read the user's Google Calendar events in a date/time window (defaults to the next 7 days).",
            parameters={
                "type": "object",
                "properties": {
                    "start": {"type": "string", "description": "ISO date/datetime; default now."},
                    "end": {"type": "string", "description": "ISO date/datetime; default 7 days after start."},
                },
            },
        ),
        handler=_read_calendar,
    ),
]


WRITE_TOOLS: list[Tool] = [
    Tool(
        definition=ToolDefinition(
            name="create_task",
            description="Create a new task for the user. Needs the user's confirmation.",
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "due_date": {"type": "string", "description": "ISO date, optional."},
                    "urgency": {"type": "string", "enum": ["low", "medium", "high"]},
                },
                "required": ["title"],
            },
        ),
        handler=_create_task,
        writes=True,
        confirm_label=lambda a: f"Create task “{(a.get('title') or '').strip()[:60] or '…'}”?",
    ),
    Tool(
        definition=ToolDefinition(
            name="complete_task",
            description="Mark one of the user's open tasks (matched by a title substring) as done.",
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "A substring of the task's title."}},
                "required": ["query"],
            },
        ),
        handler=_complete_task,
        writes=True,
        confirm_label=lambda a: f"Mark the task matching “{a.get('query', '')}” done?",
    ),
    Tool(
        definition=ToolDefinition(
            name="create_goal",
            description="Create a new goal for the user. Needs the user's confirmation.",
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "horizon": {"type": "string", "enum": ["short_term", "long_term"]},
                },
                "required": ["title"],
            },
        ),
        handler=_create_goal,
        writes=True,
        confirm_label=lambda a: f"Create goal “{(a.get('title') or '').strip()[:60] or '…'}”?",
    ),
    Tool(
        definition=ToolDefinition(
            name="update_goal_status",
            description="Change a goal's status (open, paused, done, dropped), matched by a title substring.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "A substring of the goal's title."},
                    "status": {"type": "string", "enum": list(GOAL_STATUSES)},
                },
                "required": ["query", "status"],
            },
        ),
        handler=_update_goal_status,
        writes=True,
        confirm_label=lambda a: f"Set the goal matching “{a.get('query', '')}” to {a.get('status', '?')}?",
    ),
    Tool(
        definition=ToolDefinition(
            name="link_task_to_goal",
            description="Link one of the user's open tasks to one of their goals (both matched by a title substring).",
            parameters={
                "type": "object",
                "properties": {
                    "task_query": {"type": "string"},
                    "goal_query": {"type": "string"},
                },
                "required": ["task_query", "goal_query"],
            },
        ),
        handler=_link_task_to_goal,
        writes=True,
        confirm_label=lambda a: f"Link task “{a.get('task_query', '')}” to goal “{a.get('goal_query', '')}”?",
    ),
]


# What the chat agent is given: read tools run inline, write tools suspend for confirmation.
AGENT_TOOLS: list[Tool] = READ_TOOLS + WRITE_TOOLS
