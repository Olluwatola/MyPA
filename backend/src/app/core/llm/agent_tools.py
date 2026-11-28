"""The read tools the agent runs inline (plan §7-read). Every handler wraps existing
CRUD/core — no new business logic — and is scoped to `user_id`. Observations are plain
text the model reads back; a handler returns a short "nothing found" string rather than
raising, so an empty result is a normal observation, not an error.

Write tools (confirm-gated) and the Notion suite land in later slices.
"""

import uuid as uuid_pkg
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_integration_connections import crud_integration_connections
from ...crud.crud_tasks import crud_tasks
from ...schemas.task import TaskRead
from ..goals.context import format_goals_for_chat, load_open_goals
from ..integrations.google_calendar import calendar_list_events, parse_calendar_event
from ..integrations.token_refresh import get_valid_access_token
from .agent import Tool
from .provider import ToolDefinition
from .retrieval import search_similar_memories

TASK_TOOL_LIMIT = 50
CALENDAR_DEFAULT_DAYS = 7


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
