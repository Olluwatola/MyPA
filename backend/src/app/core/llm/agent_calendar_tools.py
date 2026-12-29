"""The agent's calendar tools (1.20). It only ever proposes: every create, move or cancel is matched
first, shown to the user with its time and guests, and asked about each time (`prepare` tools ignore
"Always"). Events are the user's primary calendar; a recurring event means that one occurrence."""

import hashlib
import re
import uuid as uuid_pkg
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_access_audits import crud_ai_access_audits
from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...crud.crud_integration_connections import crud_integration_connections
from ...crud.crud_users import crud_users
from ...schemas.ai_access_audit import AiAccessAuditCreateInternal
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ..briefing.schedule import user_zone
from ..integrations.dedup import is_item_unchanged, mark_item_synced
from ..integrations.google_calendar import (
    calendar_list_events,
    calendar_write_event,
    capped_guests,
    capped_title,
    parse_calendar_event,
)
from ..integrations.google_scopes import RECONNECT, has_scope
from ..integrations.token_refresh import get_valid_access_token
from .agent import Prepared, Tool, ToolActionFailed
from .provider import ToolDefinition
from .transcript import run_transcript

EVENT_LIMIT = 30
SEARCH_AHEAD = timedelta(days=90)  # shortcut: how far ahead a change looks unless a date is given
EMAIL_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# Whose text may introduce an address: the user's own answers, and records read in this run.
ADDRESS_SOURCES = ("ask_user", "find_events", "read_calendar", "search_email", "read_email", "find_contact")

async def _user_zone(db: AsyncSession, user_id: uuid_pkg.UUID) -> tzinfo:
    user = await crud_users.get(db=db, id=user_id)
    return user_zone(user["timezone"]) if user else UTC


def known_addresses() -> set[str]:
    """Addresses the user typed, or that a record read in this run carries."""
    work = run_transcript.get() or []
    names = {call.id: call.name for m in work for call in (m.tool_calls or [])}
    texts = [
        m.content or ""
        for m in work
        if m.role == "user" or (m.role == "tool" and names.get(m.tool_call_id or "") in ADDRESS_SOURCES)
    ]
    return {address.lower() for text in texts for address in EMAIL_ADDRESS.findall(text)}


def check_addresses(addresses: list[str]) -> list[str]:
    """Refuses any address the model could have made up."""
    known = known_addresses()
    cleaned = [a.strip().lower() for a in addresses if a and a.strip()]
    unknown = [a for a in cleaned if a not in known]
    if unknown:
        raise ToolActionFailed(
            f"I don't know the address {', '.join(unknown)}. Look it up with find_contact, or ask the user to type it."
        )
    return list(dict.fromkeys(cleaned))


async def google_token(db: AsyncSession, user_id: uuid_pkg.UUID, kind: str, scope: str | None = None) -> str:
    """An access token for the user's `calendar` or `email` connection, checking the permission first."""
    connection = await crud_integration_connections.get(
        db=db, user_id=user_id, type=kind, provider="google", revoked_at=None
    )
    if not connection:
        raise ToolActionFailed(f"The user's Google {kind} isn't connected. Tell them to connect it in Settings.")
    if scope and not has_scope(connection, scope):
        raise ToolActionFailed(RECONNECT)
    return await get_valid_access_token(db, connection)


async def log_reads(db: AsyncSession, user_id: uuid_pkg.UUID, kind: str, refs: list[str], purpose: str) -> None:
    """One `ai_access_audit` row per outside record the agent read."""
    for ref in refs:
        await crud_ai_access_audits.create(
            db=db,
            object=AiAccessAuditCreateInternal(
                user_id=user_id, actor="chat_agent", source_type=kind, source_ref=ref, purpose=purpose
            ),
        )


async def log_action(db: AsyncSession, user_id: uuid_pkg.UUID, action: str, ref: str) -> None:
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id, conversation_id=None, prompt_version="agent-actions@1", steps=0, verified=False,
            tools=[{"engine": "chat_agent", "action": action, "ref": ref}],
        ),
    )


def event_ref(event_id: str) -> str:
    """A short handle the model can copy; real event ids are too long for it."""
    return "ev-" + hashlib.sha1(event_id.encode()).hexdigest()[:6]


def _moment(value: Any, zone: tzinfo) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        raise ToolActionFailed(f"“{value}” isn't a date and time. Write it like 2027-01-01T13:00.") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)  # the user's wall clock


def _when(event: dict[str, Any], zone: tzinfo) -> str:
    start, end = event.get("start", {}), event.get("end", {})
    if not start.get("dateTime"):
        return f"{start.get('date', '?')} (all day)"
    first = datetime.fromisoformat(start["dateTime"]).astimezone(zone)
    last = datetime.fromisoformat(end["dateTime"]).astimezone(zone)
    return f"{first:%a} {first.day} {first:%b %Y}, {first:%H:%M}–{last:%H:%M}"


def _guests(event: dict[str, Any]) -> list[str]:
    return [a["email"] for a in event.get("attendees", []) if a.get("email") and not a.get("self")]


def _emailing(guests: list[str]) -> str:
    return f" Google will email: {', '.join(guests)}." if guests else ""


async def _find_events(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    token = await google_token(db, user_id, "calendar")
    zone = await _user_zone(db, user_id)
    start = _moment(args["start"], zone) if args.get("start") else datetime.now(UTC)
    end = _moment(args["end"], zone) if args.get("end") else start + timedelta(days=14)
    query = str(args.get("query") or "").strip().lower()
    events = [
        e for e in await calendar_list_events(token, start, end) if query in str(e.get("summary", "")).lower()
    ][:EVENT_LIMIT]
    if not events:
        return "No matching events in that window."
    await log_reads(db, user_id, "calendar", [e["id"] for e in events], "agent listed events")
    lines = []
    for event in events:
        guests = f" — guests: {capped_guests(_guests(event))}" if _guests(event) else ""
        lines.append(f"- [{event_ref(event['id'])}] {capped_title(event)}, {_when(event, zone)}{guests}")
    return "\n".join(lines)


async def _one_event(
    db: AsyncSession, user_id: uuid_pkg.UUID, args: dict
) -> tuple[dict[str, Any], tzinfo]:
    """The single event a move or cancel means, by its reference or title words."""
    wanted = str(args.get("event") or "").strip().lower()
    if not wanted:
        raise ToolActionFailed("Say which event: its reference from find_events, or words from its title.")
    token = await google_token(db, user_id, "calendar", "calendar.events")
    zone = await _user_zone(db, user_id)
    if args.get("date"):
        start = _moment(args["date"], zone).replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
    else:
        start = datetime.now(UTC) - timedelta(days=1)
        end = start + SEARCH_AHEAD
    events = await calendar_list_events(token, start, end)
    matches = [e for e in events if event_ref(e["id"]) == wanted] or [
        e for e in events if wanted in str(e.get("summary", "")).lower()
    ]
    if not matches:
        raise ToolActionFailed(f"No event matches “{wanted}”. Use find_events to see what is there.")
    if len(matches) > 1:
        listed = "; ".join(f"[{event_ref(e['id'])}] {e.get('summary')} {_when(e, zone)}" for e in matches[:5])
        raise ToolActionFailed(f"Several events match: {listed}. Ask the user which one, then use its reference.")
    await log_reads(db, user_id, "calendar", [matches[0]["id"]], "agent matched an event to change")
    return matches[0], zone


def _slot(start: datetime, end: datetime) -> dict[str, Any]:
    return {
        "start": {"dateTime": start.isoformat(), "date": None},
        "end": {"dateTime": end.isoformat(), "date": None},
    }


async def _prepare_create(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> Prepared:
    title = str(args.get("title") or "").strip()
    if not title or not args.get("start"):
        raise ToolActionFailed("An event needs a title and a start.")
    await google_token(db, user_id, "calendar", "calendar.events")
    zone = await _user_zone(db, user_id)
    start = _moment(args["start"], zone)
    end = _moment(args["end"], zone) if args.get("end") else start + timedelta(hours=1)
    if end <= start:
        raise ToolActionFailed("The event must end after it starts.")
    guests = check_addresses(list(args.get("guests") or []))
    location = str(args.get("location") or "").strip()
    when = _when(_slot(start, end), zone)
    place = f" at {location}" if location else ""
    return Prepared(
        label=f"Create “{title[:100]}” on {when}{place}?{_emailing(guests)}",
        ids=[], titles=[], keep_label="",
        arguments={"title": title, "start": start.isoformat(), "end": end.isoformat(), "guests": guests},
    )


async def _remember(db: AsyncSession, user_id: uuid_pkg.UUID, event: dict[str, Any]) -> None:
    """Records the event as already read, so the calendar webhook doesn't turn our own change into a task."""
    content = parse_calendar_event(event)
    _, existing = await is_item_unchanged(db, user_id, "calendar", event["id"], content)
    memory_record_id = existing["memory_record_id"] if existing else None
    await mark_item_synced(db, user_id, "calendar", event["id"], content, memory_record_id, existing)


async def _create_event(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    token = await google_token(db, user_id, "calendar", "calendar.events")
    body = {
        "summary": args["title"],
        **_slot(datetime.fromisoformat(args["start"]), datetime.fromisoformat(args["end"])),
    }
    if args.get("location"):
        body["location"] = args["location"]
    if args.get("guests"):
        body["attendees"] = [{"email": guest} for guest in args["guests"]]
    event = await calendar_write_event(token, "POST", None, body, notify=bool(args.get("guests")))
    await _remember(db, user_id, event)
    await log_action(db, user_id, "event_created", event["id"])
    return f"Created the event “{args['title']}”."


async def _prepare_move(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> Prepared:
    if not args.get("new_start"):
        raise ToolActionFailed("Give new_start, the date and time to move it to.")
    event, zone = await _one_event(db, user_id, args)
    start = _moment(args["new_start"], zone)
    if args.get("new_end"):
        end = _moment(args["new_end"], zone)
    else:
        old = event.get("start", {}).get("dateTime")
        length = (
            datetime.fromisoformat(event["end"]["dateTime"]) - datetime.fromisoformat(old)
            if old
            else timedelta(hours=1)
        )
        end = start + length
    if end <= start:
        raise ToolActionFailed("The event must end after it starts.")
    guests = _guests(event)
    title = str(event.get("summary", "(no title)"))
    return Prepared(
        label=(
            f"Move “{title[:100]}” from {_when(event, zone)} to {_when(_slot(start, end), zone)}?{_emailing(guests)}"
        ),
        ids=[event["id"]], titles=[title[:60]], keep_label="",
        arguments={"title": title, "new_start": start.isoformat(), "new_end": end.isoformat(), "guests": guests},
    )


async def _move_event(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    token = await google_token(db, user_id, "calendar", "calendar.events")
    body = _slot(datetime.fromisoformat(args["new_start"]), datetime.fromisoformat(args["new_end"]))
    event = await calendar_write_event(token, "PATCH", args["ids"][0], body, notify=bool(args.get("guests")))
    await _remember(db, user_id, event)
    await log_action(db, user_id, "event_moved", event["id"])
    return f"Moved “{args['title']}”."


async def _prepare_cancel(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> Prepared:
    event, zone = await _one_event(db, user_id, args)
    guests = _guests(event)
    title = str(event.get("summary", "(no title)"))
    return Prepared(
        label=f"Cancel “{title[:100]}” on {_when(event, zone)}?{_emailing(guests)}",
        ids=[event["id"]], titles=[title[:60]], keep_label="",
        arguments={"title": title, "guests": guests},
    )


async def _cancel_event(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    token = await google_token(db, user_id, "calendar", "calendar.events")
    await calendar_write_event(token, "DELETE", args["ids"][0], None, notify=bool(args.get("guests")))
    await log_action(db, user_id, "event_cancelled", args["ids"][0])
    return f"Cancelled “{args['title']}”."


_EVENT = {"type": "string", "description": "The reference from find_events (ev-…) or words from the title."}
_DATE = {"type": "string", "description": "The event's current date, YYYY-MM-DD, if known."}

CALENDAR_TOOLS: list[Tool] = [
    Tool(
        definition=ToolDefinition(
            name="find_events",
            description=(
                "List calendar events with a short reference and their guests. Use it before moving or "
                "cancelling an event, or to see who is invited. For a general 'what's on' use read_calendar. "
                "start and end are ISO datetimes in the user's local time (default: the next 14 days); query "
                "is words from the title. Returns one event per line."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "query": {"type": "string"},
                },
            },
        ),
        handler=_find_events,
        outside=True,
    ),
    Tool(
        definition=ToolDefinition(
            name="create_event",
            description=(
                "Put a new event on the user's calendar ('book lunch Friday at 1'). Not for a to-do without a "
                "time (create_task) and not to move an existing event (move_event). title and start are "
                "required; end defaults to one hour later; guests are email addresses the user gave or that "
                "find_contact returned, and Google emails them. The app asks the user to confirm, so call it "
                "straight away; returns what was created."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "start": {"type": "string", "description": "ISO datetime, the user's local time."},
                    "end": {"type": "string"},
                    "location": {"type": "string"},
                    "guests": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "start"],
            },
        ),
        handler=_create_event,
        writes=True,
        prepare=_prepare_create,
    ),
    Tool(
        definition=ToolDefinition(
            name="move_event",
            description=(
                "Change when an existing event happens. For a recurring event only that occurrence moves. Not "
                "for changing a task's due date (update_task). new_start is required; new_end keeps the same "
                "length if left out. The app shows the event and its guests and asks the user to confirm."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "event": _EVENT,
                    "date": _DATE,
                    "new_start": {"type": "string", "description": "ISO datetime, the user's local time."},
                    "new_end": {"type": "string"},
                },
                "required": ["event", "new_start"],
            },
        ),
        handler=_move_event,
        writes=True,
        prepare=_prepare_move,
    ),
    Tool(
        definition=ToolDefinition(
            name="cancel_event",
            description=(
                "Cancel an existing event. For a recurring event only that occurrence. Not for deleting a task "
                "(delete_items). The app shows the event and its guests and asks the user to confirm; returns "
                "what was cancelled."
            ),
            parameters={"type": "object", "properties": {"event": _EVENT, "date": _DATE}, "required": ["event"]},
        ),
        handler=_cancel_event,
        writes=True,
        prepare=_prepare_cancel,
    ),
]
