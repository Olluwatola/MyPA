"""The read tools the agent runs inline (plan §7-read). Every handler wraps existing
CRUD/core — no new business logic — and is scoped to `user_id`. Observations are plain
text the model reads back; a handler returns a short "nothing found" string rather than
raising, so an empty result is a normal observation, not an error.

Write tools (confirm-gated) and the Notion suite land in later slices.
"""

import uuid as uuid_pkg
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_access_audits import crud_ai_access_audits
from ...crud.crud_briefing_corrections import crud_briefing_corrections
from ...crud.crud_goals import crud_goals
from ...crud.crud_integration_connections import crud_integration_connections
from ...crud.crud_memory_extraction_records import crud_memory_extraction_records
from ...crud.crud_messages import crud_messages
from ...crud.crud_tasks import crud_tasks
from ...crud.crud_users import crud_users
from ...schemas.ai_access_audit import AiAccessAuditCreateInternal
from ...schemas.briefing_correction import BriefingCorrectionRead
from ...schemas.goal import GoalCreateInternal, GoalRead
from ...schemas.item_origin import ItemOrigin
from ...schemas.message import MessageExtractionRead
from ...schemas.task import TaskCreateInternal, TaskRead
from ..briefing.corrections import log_rule_change
from ..goals.context import format_goals_for_chat, load_open_goals
from ..hours import unavailable_spans
from ..integrations.google_calendar import calendar_list_events, parse_calendar_event
from ..integrations.token_refresh import get_valid_access_token
from ..items.deletion import delete_item, undelete_item
from ..items.sticky import TASK_STICKY_FLAGS, manual_edit_flags
from ..scouring.gaps import free_time_gaps
from ..utils import queue
from .agent import Prepared, Tool, ToolActionFailed
from .agent_calendar_tools import CALENDAR_TOOLS, EVENT_LIMIT, _user_zone, log_reads
from .agent_mail_tools import MAIL_TOOLS
from .provider import ToolDefinition
from .retrieval import search_similar_memories

TASK_TOOL_LIMIT = 50
CALENDAR_DEFAULT_DAYS = 7
GOAL_STATUSES = ("open", "paused", "done", "dropped")

# The user turn that triggered this agent run (1.17), stamped as the origin of anything the agent
# creates. Set by core/llm/chat.py::bind_turn_origin per run (each arq job runs in its own context).
# shortcut: handlers only receive user_id, so a ContextVar carries it; swap to an explicit tool-context
# argument if more tools need run context.
current_turn_origin: ContextVar[ItemOrigin | None] = ContextVar("current_turn_origin", default=None)


def _agent_origin() -> dict[str, Any] | None:
    origin = current_turn_origin.get()
    return origin.as_json() if origin else None


CREATE_TOOLS = ("create_task", "create_goal", "create_event")


async def mark_handled(db: AsyncSession, tool_name: str, arguments: dict) -> None:
    """Records on the user turn that the assistant created, was refused or is waiting to create this
    item (1.18), so memory extraction leaves it alone."""
    origin = current_turn_origin.get()
    title = str(arguments.get("title") or "").strip()
    if tool_name not in CREATE_TOOLS or not title or origin is None or origin.message_id is None:
        return
    message = await crud_messages.get(db=db, id=origin.message_id, schema_to_select=MessageExtractionRead)
    if message is None:
        return
    titles = message.get("handled_titles") or []
    if title not in titles:
        await crud_messages.update(db=db, object={"handled_titles": [*titles, title]}, id=origin.message_id)


def _origin_suffix(row: dict[str, Any]) -> str:
    """` — from email "Your Netflix sign-in" (Dec 2)` (1.17), so the agent can say where an item came
    from without a second call. Empty for manual items."""
    source = row.get("source")
    if not source or source == "manual":
        return ""
    origin = row.get("origin") or {}
    label = f" “{origin['label']}”" if origin.get("label") else ""
    when = ""
    if origin.get("occurred_at"):
        occurred = datetime.fromisoformat(origin["occurred_at"])
        when = f" ({occurred:%b} {occurred.day})"
    return f" — from {source}{label}{when}"


def _format_task(row: dict[str, Any]) -> str:
    due = f", due {row['due_date'].isoformat()}" if row["due_date"] else ""
    return f"- {row['title']} [{row['status']}, urgency {row['urgency']}{due}]{_origin_suffix(row)}"


async def _search_tasks(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    status = args.get("status") or "open"
    query = (args.get("query") or "").strip().lower()
    filters: dict[str, Any] = {"user_id": user_id, "is_deleted": False}
    if status in ("open", "done"):
        filters["status"] = status
    due = args.get("due")
    if due in ("overdue", "today", "upcoming"):
        # Filtered in SQL, on the user's own date, so the limit can't hide an old overdue task.
        today = datetime.now(await _user_zone(db, user_id)).date()
        filters["due_date__lt" if due == "overdue" else "due_date" if due == "today" else "due_date__gt"] = today
    result = await crud_tasks.get_multi(
        db=db,
        limit=None,
        schema_to_select=TaskRead,
        return_total_count=False,
        sort_columns="due_date" if due else "created_at",
        sort_orders="asc" if due else "desc",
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
    lines = [_format_task(r) for r in rows[:TASK_TOOL_LIMIT]]
    total = f"{len(rows)} matching tasks"
    if len(rows) > TASK_TOOL_LIMIT:
        total += f"; only the first {TASK_TOOL_LIMIT} are listed"
    return "\n".join([total + ":", *lines])


async def _list_goals(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    goals = await load_open_goals(db, user_id)
    if not goals:
        return "No open goals."
    return "\n".join(format_goals_for_chat([goal]) + _origin_suffix(goal) for goal in goals)


async def _search_memory(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    query = (args.get("query") or "").strip()
    if not query:
        return "Provide a query to search memory."
    records = await search_similar_memories(db, user_id, query)
    if not records:
        return "No relevant memories found."
    return "\n".join(f"- {r.summary}" for r in records)


def _parse_dt(value: Any, default: datetime, zone: tzinfo = UTC) -> datetime:
    if not value:
        return default
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return default
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)  # the user's wall clock


async def _read_calendar(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    connection = await crud_integration_connections.get(
        db=db, user_id=user_id, type="calendar", provider="google", revoked_at=None
    )
    if not connection:
        return "No calendar is connected."
    now = datetime.now(UTC)
    zone = await _user_zone(db, user_id)
    start = _parse_dt(args.get("start"), now, zone)
    end = _parse_dt(args.get("end"), start + timedelta(days=CALENDAR_DEFAULT_DAYS), zone)
    access_token = await get_valid_access_token(db, connection)
    events = await calendar_list_events(access_token, start, end)
    user = await crud_users.get(db=db, id=user_id)
    free = _free_time(user, events, max(start, now).astimezone(zone), end.astimezone(zone)) if user else ""
    if not events:
        return f"No events in that window.\n{free}".strip()
    await log_reads(db, user_id, "calendar", [e["id"] for e in events if e.get("id")], "agent read calendar")
    lines = "\n".join(f"- {parse_calendar_event(e)}" for e in events[:EVENT_LIMIT])
    extra = len(events) - EVENT_LIMIT
    if extra > 0:
        lines += f"\n+{extra} more events"
    return f"{lines}\n{free}".strip()


FREE_MINUTES = 30
FREE_SLOT_LIMIT = 15


def _free_time(user: dict[str, Any], events: list[dict[str, Any]], start: datetime, end: datetime) -> str:
    """Worked out in code: the model missed gaps and offered times when the user is asleep."""

    def slots(hours: dict[str, Any]) -> str:
        gaps = free_time_gaps(events, start, end, FREE_MINUTES, unavailable_spans(hours, start, end))
        zone = start.tzinfo
        text = [
            f"{a.astimezone(zone):%a %d %b %H:%M}-{b.astimezone(zone):%H:%M}" for a, b in gaps[:FREE_SLOT_LIMIT]
        ]
        return ", ".join(text) or "none"

    return (
        f"Free slots of {FREE_MINUTES}+ minutes, already worked out. Offer only these:\n"
        f"Awake and off work: {slots(user)}\n"
        f"Awake, work hours included: {slots({**user, 'work_days': []})}"
    )


SIMULATE_DEFAULT_HOURS = 1


async def _simulate_schedule(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    """World-modelling: simulate putting something into a proposed time slot before suggesting it
    (plan §5, "simulate before suggest"). Reads the calendar for that exact window and reports
    whether it is free or what it would clash with, so the agent offers the lowest-risk option."""
    connection = await crud_integration_connections.get(
        db=db, user_id=user_id, type="calendar", provider="google", revoked_at=None
    )
    zone = await _user_zone(db, user_id)
    start = _parse_dt(args.get("start"), datetime.now(UTC), zone)
    end = _parse_dt(args.get("end"), start + timedelta(hours=SIMULATE_DEFAULT_HOURS), zone)
    if not connection:
        return "No calendar is connected, so I can't check for conflicts — say so if you suggest a time."
    access_token = await get_valid_access_token(db, connection)
    events = await calendar_list_events(access_token, start, end)
    if events:
        await log_reads(db, user_id, "calendar", [e["id"] for e in events if e.get("id")], "agent checked a time slot")
    if not events:
        return f"That slot ({start.isoformat()} to {end.isoformat()}) is free — no calendar conflicts."
    conflicts = "; ".join(parse_calendar_event(e) for e in events)
    return f"That slot conflicts with: {conflicts}. Pick another time or weigh the trade-off before suggesting it."


# ---------------- write tools (confirm-gated; plan §7-write) ----------------
# Each wraps the same CRUD the REST handlers use — no new persistence — and is scoped by
# `user_id`. Items are addressed by a title substring (the model has already seen titles via
# the read tools; task/goal ids are 36 chars a model routinely garbles), so every handler
# resolves to exactly one row or hands the model a disambiguation observation.
#
# Calendar scheduling writes and the Notion write-back are deliberately NOT here: the former
# overlaps 1.12 Scouring's scheduler (share those handlers — plan §7/§10), the latter is part
# of fold #6 (slice 11). Flagged in the decisions-log.


def _create_task_label(args: dict) -> str:
    title = (args.get("title") or "").strip()[:60] or "…"
    due = _parse_date(args.get("due_date"))
    return f"Create task “{title}”{f', due {due:%a %d %b %Y}' if due else ''}?"


def _match(rows: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    q = query.strip().lower()
    return [r for r in rows if q in r["title"].lower()]


def _resolve_one(rows: list[dict[str, Any]], query: str, noun: str) -> dict[str, Any]:
    """Resolve a title substring to exactly one row, or raise `ToolActionFailed` (the action
    didn't happen — no match, or ambiguous). The message still guides the model to ask."""
    matches = _match(rows, query)
    if not matches:
        raise ToolActionFailed(f"No {noun} matches “{query}”. Use the search or list tool to get the exact title.")
    if len(matches) > 1:
        titles = ", ".join(f"“{m['title']}”" for m in matches[:5])
        raise ToolActionFailed(f"Several {noun}s match “{query}”: {titles}. Ask the user which one.")
    return matches[0]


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
        db=db, user_id=user_id, is_deleted=False, status="open", limit=None,
        schema_to_select=TaskRead, return_total_count=False,
    )
    return list(result["data"])  # type: ignore[arg-type]


async def _live_goals(db: AsyncSession, user_id: uuid_pkg.UUID) -> list[dict[str, Any]]:
    result = await crud_goals.get_multi(
        db=db, user_id=user_id, is_deleted=False, limit=None,
        schema_to_select=GoalRead, return_total_count=False,
    )
    return list(result["data"])  # type: ignore[arg-type]


async def _create_task(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    title = (args.get("title") or "").strip()
    if not title:
        raise ToolActionFailed("A task needs a title.")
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
            origin=_agent_origin(),
        ),
        schema_to_select=TaskRead,
    )
    await mark_handled(db, "create_task", args)
    return f"Created task “{created['title']}”."


async def _complete_task(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    query = (args.get("query") or "").strip()
    if not query:
        raise ToolActionFailed("Provide the task to complete.")
    task = _resolve_one(await _open_tasks(db, user_id), query, "open task")
    await crud_tasks.update(db=db, object={"status": "done"}, id=task["id"])
    await _enqueue_status_sync("task", task["id"])
    return f"Marked “{task['title']}” done."


def _task_changes(args: dict) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if title := str(args.get("title") or "").strip():
        changes["title"] = title[:255]
    if args.get("due_date"):
        due = _parse_date(args["due_date"])
        if due is None:
            raise ToolActionFailed("due_date must be a date written YYYY-MM-DD.")
        changes["due_date"] = due
    if args.get("urgency"):
        if args["urgency"] not in ("low", "medium", "high"):
            raise ToolActionFailed("urgency must be low, medium or high.")
        changes["urgency"] = args["urgency"]
    return changes


async def _update_task(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    query = (args.get("query") or "").strip()
    changes = _task_changes(args)
    if not query or not changes:
        raise ToolActionFailed("Give query (part of the title) and at least one of title, due_date or urgency.")
    task = _resolve_one(await _open_tasks(db, user_id), query, "open task")
    # A change the user asked for is theirs: extraction must not overwrite it later.
    await crud_tasks.update(db=db, object=changes | manual_edit_flags(changes, TASK_STICKY_FLAGS), id=task["id"])
    return f"Updated “{changes.get('title', task['title'])}”."


def _update_task_label(args: dict) -> str:
    parts = []
    if title := str(args.get("title") or "").strip():
        parts.append(f"rename to “{title[:60]}”")
    if due := _parse_date(args.get("due_date")):
        parts.append(f"due {due:%a} {due.day} {due:%b %Y}")
    if args.get("urgency"):
        parts.append(f"urgency {args['urgency']}")
    return f"Change the task matching “{args.get('query', '')}”: {', '.join(parts) or 'nothing'}?"


async def _create_goal(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    title = (args.get("title") or "").strip()
    if not title:
        raise ToolActionFailed("A goal needs a title.")
    horizon = args.get("horizon") if args.get("horizon") in ("short_term", "long_term") else None
    created = await crud_goals.create(
        db=db,
        object=GoalCreateInternal(
            user_id=user_id,
            source="conversation",
            title=title[:255],
            description=args.get("description"),
            horizon=horizon,  # type: ignore[arg-type]
            origin=_agent_origin(),
        ),
        schema_to_select=GoalRead,
    )
    await mark_handled(db, "create_goal", args)
    return f"Created goal “{created['title']}”."


async def _update_goal_status(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    query = (args.get("query") or "").strip()
    status = args.get("status")
    if not query:
        raise ToolActionFailed("Provide the goal to update.")
    if status not in GOAL_STATUSES:
        raise ToolActionFailed(f"Status must be one of: {', '.join(GOAL_STATUSES)}.")
    goal = _resolve_one(await _live_goals(db, user_id), query, "goal")
    await crud_goals.update(db=db, object={"status": status}, id=goal["id"])
    await _enqueue_status_sync("goal", goal["id"])
    return f"Set goal “{goal['title']}” to {status}."


async def _link_task_to_goal(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    task_query = (args.get("task_query") or "").strip()
    goal_query = (args.get("goal_query") or "").strip()
    if not task_query or not goal_query:
        raise ToolActionFailed("Provide both a task and a goal.")
    task = _resolve_one(await _open_tasks(db, user_id), task_query, "open task")
    goal = _resolve_one(await _live_goals(db, user_id), goal_query, "goal")
    await crud_tasks.update(db=db, object={"goal_id": goal["id"], "goal_id_manually_set": True}, id=task["id"])
    return f"Linked “{task['title']}” to goal “{goal['title']}”."


MATCH_LIMIT = 9  # the most titles one question lists
# shortcut: matches within the 1000 newest items; search in SQL if a user ever has more.
MATCH_SCAN_LIMIT = 1000


async def _match_for_change(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict, *, restore: bool) -> Prepared:
    """The items a delete (live ones) or restore (deleted ones, newest first) would touch. Writes one
    `ai_access_audit` row per matched item."""
    item_type = args.get("item_type")
    query = (args.get("query") or "").strip()
    if item_type not in ("task", "goal") or not (query or restore):
        raise ToolActionFailed("Provide item_type (task or goal) and part of the title.")
    crud: Any = crud_tasks if item_type == "task" else crud_goals
    result = await crud.get_multi(
        db=db, user_id=user_id, is_deleted=restore, limit=MATCH_SCAN_LIMIT,
        schema_to_select=TaskRead if item_type == "task" else GoalRead, return_total_count=False,
        sort_columns="deleted_at" if restore else "created_at", sort_orders="desc",
    )
    noun = f"deleted {item_type}" if restore else item_type
    matches = _match(list(result["data"]), query)
    if not query:
        matches = matches[:MATCH_LIMIT]
    if not matches:
        raise ToolActionFailed(f"No {noun} matches “{query}”.")
    if len(matches) > MATCH_LIMIT:
        raise ToolActionFailed(f"More than {MATCH_LIMIT} {noun}s match “{query}”. Ask the user to narrow it down.")
    for item in matches:
        await crud_ai_access_audits.create(
            db=db,
            object=AiAccessAuditCreateInternal(
                user_id=user_id, actor="chat_agent", source_type=item_type, source_id=item["id"],
                purpose=f"agent asked to {'restore' if restore else 'delete'} item",
            ),
        )
    verb = "Bring back" if restore else "Delete"
    label = (
        f"{verb} {item_type} “{matches[0]['title'][:60]}”?"
        if len(matches) == 1
        else f"Which {item_type}s should I {'bring back' if restore else 'delete'}?"
    )
    return Prepared(
        label=label,
        ids=[str(item["id"]) for item in matches],
        titles=[item["title"][:60] for item in matches],
        keep_label="Leave them deleted" if restore else "Keep them all",
    )


async def _change_items(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict, *, restore: bool) -> str:
    """Acts on the ids the user approved, and only those."""
    item_type = args["item_type"]
    crud: Any = crud_tasks if item_type == "task" else crud_goals
    titles = []
    for raw_id in args.get("ids") or []:
        item = await crud.get(db=db, id=uuid_pkg.UUID(raw_id), user_id=user_id, is_deleted=restore)
        if not item:
            continue
        await (undelete_item if restore else delete_item)(db, item_type, item["id"])
        titles.append(f"“{item['title']}”")
    if not titles:
        raise ToolActionFailed(f"Nothing to {'restore' if restore else 'delete'}: already done.")
    # Without this the model asks again about the ones the user left unticked.
    note = " The user chose exactly these: anything else that matched was left on purpose, so don't ask about it."
    if restore and item_type == "goal":
        note += " Tasks that were unlinked when it was deleted stay unlinked: tell the user."
    return f"{'Restored' if restore else 'Deleted'} {item_type} {', '.join(titles)}.{note}"


async def _delete_items(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    return await _change_items(db, user_id, args, restore=False)


async def _restore_item(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    return await _change_items(db, user_id, args, restore=True)


def _change_parameters(query_help: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "item_type": {"type": "string", "enum": ["task", "goal"]},
            "query": {"type": "string", "description": query_help},
        },
        "required": ["item_type", "query"],
    }


async def _get_item_origin(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    """Where one task or goal came from (1.17): its recorded origin plus the remembered summary of the
    source, all from the database — no live Gmail/Calendar fetch. Each call writes one
    `ai_access_audit` row (the AI read a personal record)."""
    item_type = args.get("item_type")
    name = (args.get("name") or "").strip()
    if item_type not in ("task", "goal") or not name:
        raise ToolActionFailed("Provide item_type (task or goal) and the item's name.")
    if item_type == "task":
        result = await crud_tasks.get_multi(
            db=db, user_id=user_id, is_deleted=False, limit=None,
            schema_to_select=TaskRead, return_total_count=False, sort_columns="created_at", sort_orders="desc",
        )
        rows = list(result["data"])  # type: ignore[arg-type]
    else:
        rows = await _live_goals(db, user_id)
    item = _resolve_one(rows, name, item_type)
    await crud_ai_access_audits.create(
        db=db,
        object=AiAccessAuditCreateInternal(
            user_id=user_id, actor="chat_agent", source_type=item_type, source_id=item["id"],
            purpose="agent traced item origin",
        ),
    )

    lines = [f"{item_type.capitalize()} “{item['title']}” — source: {item['source']}."]
    origin = item.get("origin")
    if item["source"] == "manual":
        lines.append("The user added it themselves.")
    elif not origin:
        lines.append("No source recorded (it predates source tracking).")
    else:
        details = {
            "Kind": origin.get("kind"),
            "From": origin.get("label"),
            "When": origin.get("occurred_at"),
            "Link": origin.get("url"),
            "Source id": origin.get("ref"),
            "Quote": f"“{origin['excerpt']}”" if origin.get("excerpt") else None,
            "Confidence": origin.get("confidence"),
        }
        lines += [f"{key}: {value}" for key, value in details.items() if value is not None]
    if item.get("memory_record_id"):
        record = await crud_memory_extraction_records.get(db=db, id=item["memory_record_id"], user_id=user_id)
        if record:
            lines.append(f"What was remembered from the source: {record['summary']}")
    return "\n".join(lines)


async def _briefing_rules(db: AsyncSession, user_id: uuid_pkg.UUID) -> list[dict[str, Any]]:
    result = await crud_briefing_corrections.get_multi(
        db=db, user_id=user_id, invalidated_at=None, limit=TASK_TOOL_LIMIT, sort_columns="created_at",
        sort_orders="desc", schema_to_select=BriefingCorrectionRead, return_total_count=False,
    )
    return list(result["data"])  # type: ignore[arg-type]


async def _list_briefing_rules(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    rules = await _briefing_rules(db, user_id)
    return "\n".join(f"- {r['text']}" for r in rules) or "No briefing rules are saved."


async def _match_rules(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> Prepared:
    """The rules a removal could mean; no query means the newest ("forget that rule")."""
    query = (args.get("query") or "").strip().lower()
    rules = [r for r in await _briefing_rules(db, user_id) if query in r["text"].lower()]
    matches = rules[: MATCH_LIMIT if query else 1]
    if not matches:
        raise ToolActionFailed("No saved briefing rule matches that. Use list_briefing_rules to see them.")
    label = (
        f"Forget the rule “{matches[0]['text'][:80]}”?" if len(matches) == 1 else "Which rules should I forget?"
    )
    return Prepared(
        label=label,
        ids=[str(r["id"]) for r in matches],
        titles=[r["text"][:60] for r in matches],
        keep_label="Keep them all",
    )


async def _remove_briefing_rule(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    wanted = set(args.get("ids") or [])
    gone = [r for r in await _briefing_rules(db, user_id) if str(r["id"]) in wanted]
    if not gone:
        raise ToolActionFailed("That rule is already gone.")
    for rule in gone:
        await crud_briefing_corrections.update(db=db, object={"invalidated_at": datetime.now(UTC)}, id=rule["id"])
        await log_rule_change(db, user_id, "removed", rule["id"])
    return "Forgot: " + "; ".join(f"“{r['text']}”" for r in gone)


READ_TOOLS: list[Tool] = [
    Tool(
        definition=ToolDefinition(
            name="list_briefing_rules",
            description=(
                "List the standing rules the user gave for how morning briefings are written. Use it when they "
                "ask what rules you follow, or before removing one. Not for tasks or goals. No parameters. "
                "Returns one rule per line."
            ),
            parameters={"type": "object", "properties": {}},
        ),
        handler=_list_briefing_rules,
    ),
    Tool(
        definition=ToolDefinition(
            name="search_tasks",
            description=(
                "List or search the user's tasks. Use it for any question about what they have to do, and before "
                "changing a task if unsure of its title. Not for calendar events. query is part of the title or "
                "description; status is open (default), done or all; due keeps only overdue, today or upcoming. "
                "Returns one task per line with status, urgency, due date and source."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional case-insensitive substring to match."},
                    "status": {"type": "string", "enum": ["open", "done", "all"], "description": "Default: open."},
                    "due": {
                        "type": "string",
                        "enum": ["overdue", "today", "upcoming"],
                        "description": "Only tasks whose due date is before, on or after today.",
                    },
                },
            },
        ),
        handler=_search_tasks,
    ),
    Tool(
        definition=ToolDefinition(
            name="list_goals",
            description=(
                "List the user's open goals. Use it when they ask about goals or what to focus on. Not for tasks. "
                "No parameters. Returns one goal per line."
            ),
            parameters={"type": "object", "properties": {}},
        ),
        handler=_list_goals,
    ),
    Tool(
        definition=ToolDefinition(
            name="get_item_origin",
            description=(
                "Say where one task or goal came from: the email, calendar event, chat or Notion block, when, a "
                "link and the quote that made it one. Use it when asked 'where is this from' or 'why is this on "
                "my list'. Not for listing items. item_type is task or goal; name is part of its title. Returns "
                "the recorded source."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "item_type": {"type": "string", "enum": ["task", "goal"]},
                    "name": {"type": "string", "description": "The task or goal title, or a distinctive part of it."},
                },
                "required": ["item_type", "name"],
            },
        ),
        handler=_get_item_origin,
    ),
    Tool(
        definition=ToolDefinition(
            name="search_memory",
            description=(
                "Search what is remembered about the user (people, preferences, past facts). Use it when the "
                "remembered context you were given isn't enough. Not for tasks, goals or calendar events. query "
                "is what to look for. Returns matching facts."
            ),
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
            description=(
                "Read the user's Google Calendar events in a window. Use it for 'what's on' questions. Not for "
                "tasks. start and end are ISO dates or datetimes in the user's local time; the default is the "
                "next 7 days. Returns one event per line."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "start": {"type": "string", "description": "ISO date/datetime; default now."},
                    "end": {"type": "string", "description": "ISO date/datetime; default 7 days after start."},
                },
            },
        ),
        handler=_read_calendar,
        outside=True,
    ),
    Tool(
        definition=ToolDefinition(
            name="simulate_schedule",
            description=(
                "Check whether a time slot is free before you suggest it. Use it every time you are about to "
                "propose a time. Not for listing events. start and end are ISO datetimes in the user's local "
                "time; end defaults to one hour after start. Returns free, or what it would clash with."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "start": {"type": "string", "description": "ISO date/datetime of the proposed slot's start."},
                    "end": {"type": "string", "description": "ISO date/datetime; default one hour after start."},
                },
                "required": ["start"],
            },
        ),
        handler=_simulate_schedule,
        outside=True,
    ),
]


WRITE_TOOLS: list[Tool] = [
    Tool(
        definition=ToolDefinition(
            name="create_task",
            description=(
                "Create a new task. Use it when the user asks to add something to do. Not to change a task that "
                "exists (update_task) and not for a calendar event. title is required; due_date is YYYY-MM-DD; "
                "urgency is low, medium or high. Asks the user to confirm; returns the created title."
            ),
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
        always_allowed=True,
        confirm_label=_create_task_label,
    ),
    Tool(
        definition=ToolDefinition(
            name="update_task",
            description=(
                "Change an open task's due date, urgency or title. Use it for 'move it to Friday', "
                "'make it urgent' or a rename. Not for marking it done (complete_task) and not for calendar "
                "events. query is part of the current title and must match exactly one; due_date is "
                "YYYY-MM-DD. Asks the user to confirm; returns what changed, or why not."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "A substring of the task's current title."},
                    "title": {"type": "string", "description": "The new title."},
                    "due_date": {"type": "string", "description": "The new due date, YYYY-MM-DD."},
                    "urgency": {"type": "string", "enum": ["low", "medium", "high"]},
                },
                "required": ["query"],
            },
        ),
        handler=_update_task,
        writes=True,
        always_allowed=True,
        confirm_label=_update_task_label,
    ),
    Tool(
        definition=ToolDefinition(
            name="complete_task",
            description=(
                "Mark one open task done. Use it when the user says they did it. Never for deleting "
                "(delete_items). query is part of the task's title and must match exactly one. Asks the user to "
                "confirm; returns what was marked done, or why not."
            ),
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "A substring of the task's title."}},
                "required": ["query"],
            },
        ),
        handler=_complete_task,
        writes=True,
        always_allowed=True,
        confirm_label=lambda a: f"Mark the task matching “{a.get('query', '')}” done?",
    ),
    Tool(
        definition=ToolDefinition(
            name="create_goal",
            description=(
                "Create a new goal: a lasting aim, not a single action (that is a task). title is required; "
                "horizon is short_term or long_term. Asks the user to confirm; returns the created title."
            ),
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
        always_allowed=True,
        confirm_label=lambda a: f"Create goal “{(a.get('title') or '').strip()[:60] or '…'}”?",
    ),
    Tool(
        definition=ToolDefinition(
            name="update_goal_status",
            description=(
                "Set a goal to open, paused, done or dropped. Use it when the user pauses, finishes or gives up a "
                "goal. Never for deleting (delete_items). query is part of the goal's title and must match "
                "exactly one. Asks the user to confirm; returns the new status, or why not."
            ),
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
        always_allowed=True,
        confirm_label=lambda a: f"Set the goal matching “{a.get('query', '')}” to {a.get('status', '?')}?",
    ),
    Tool(
        definition=ToolDefinition(
            name="link_task_to_goal",
            description=(
                "Attach an open task to a goal. Use it when the user says a task counts towards a goal. Not for "
                "Notion blocks. task_query and goal_query are parts of the titles and must each match exactly "
                "one. Asks the user to confirm; returns what was linked."
            ),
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
        always_allowed=True,
        confirm_label=lambda a: f"Link task “{a.get('task_query', '')}” to goal “{a.get('goal_query', '')}”?",
    ),
    Tool(
        definition=ToolDefinition(
            name="delete_items",
            description=(
                "Delete tasks or goals whose title contains the query. Use it for delete or remove requests; call "
                "it straight away, because the app shows the matches and asks which to delete. Not for calendar "
                "events or for marking things done. item_type is task or goal; query is part of the title. "
                "Returns what was deleted."
            ),
            parameters=_change_parameters("A word or substring of the title, e.g. 'gym'."),
        ),
        handler=_delete_items,
        writes=True,
        prepare=lambda db, user_id, args: _match_for_change(db, user_id, args, restore=False),
    ),
    Tool(
        definition=ToolDefinition(
            name="remove_briefing_rule",
            description=(
                "Forget a standing briefing rule ('forget that rule', 'show standups again'). Not for tasks or "
                "goals. query is a word from the rule, or empty for the newest. The app asks the user to confirm; "
                "returns the rule forgotten."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "A word from the rule; empty for the newest one."}
                },
            },
        ),
        handler=_remove_briefing_rule,
        writes=True,
        prepare=_match_rules,
    ),
    Tool(
        definition=ToolDefinition(
            name="restore_item",
            description=(
                "Bring back a deleted task or goal, or a calendar task closed because its day passed ('bring it "
                "back', 'undo that delete'). item_type is task or goal; query is part of the title, or empty for "
                "the most recently deleted. The app asks the user to confirm; returns what was restored."
            ),
            parameters=_change_parameters("Part of the deleted title, or empty for the most recently deleted."),
        ),
        handler=_restore_item,
        writes=True,
        prepare=lambda db, user_id, args: _match_for_change(db, user_id, args, restore=True),
    ),
]


# ---------------- interrupt tool (asks the user mid-run; plan §1.11) ----------------


async def _ask_user(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    """Never called: an interrupts tool suspends the run before its handler would run; the user's
    answer becomes the observation (core/llm/agent.py)."""
    raise RuntimeError("ask_user suspends the run — its handler is never executed.")


ASK_USER_TOOL = Tool(
    definition=ToolDefinition(
        name="ask_user",
        description=(
            "Ask the user a question in the middle of a task and wait. Use it only for a decision or detail "
            "that only they have. Not to confirm a change: the app already asks. question is the text; "
            "options are up to 3 short labels, or up to 9 when multiselect is true; the user may type their "
            "own. Returns what they chose."
        ),
        parameters={
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "options": {"type": "array", "items": {"type": "string"}, "description": "Short option labels."},
                "multiselect": {"type": "boolean", "description": "Default false (pick one)."},
            },
            "required": ["question", "options"],
        },
    ),
    handler=_ask_user,
    interrupts=True,
)


# What the chat agent is given: read tools run inline, write tools suspend for confirmation,
# ask_user suspends to collect the user's answer.
AGENT_TOOLS: list[Tool] = READ_TOOLS + WRITE_TOOLS + CALENDAR_TOOLS + MAIL_TOOLS + [ASK_USER_TOOL]
