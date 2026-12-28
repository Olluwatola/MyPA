"""Google Calendar API calls — plain `httpx`, same retry pattern as gmail.py."""

from datetime import datetime
from typing import Any

import httpx

from ...schemas.item_origin import ItemOrigin
from ..config import settings
from ..logger import logging
from ..utils.http_retry import execute_with_retry

CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
CALENDAR_EVENTS_BASE = f"{CALENDAR_API_BASE}/calendars/primary/events"

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503})

logger = logging.getLogger(__name__)


def _headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


async def calendar_watch(access_token: str, channel_id: str, channel_token: str, webhook_url: str) -> dict[str, Any]:
    """Registers (or renews) an `events.watch()` push channel. Returns Google's
    response, carrying `resourceId` and `expiration` (epoch ms) — persisted alongside
    `channel_id`/`channel_token` on the connection row.

    The webhook URL is read here, at registration time, never at request-handling time
    (see api/v1/webhooks_google_calendar.py) — identical code whether it came from a
    tunnel or a real domain."""
    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.post(
                f"{CALENDAR_EVENTS_BASE}/watch",
                headers=_headers(access_token),
                json={"id": channel_id, "type": "web_hook", "address": webhook_url, "token": channel_token},
                timeout=30.0,
            )

        response = await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)
    response.raise_for_status()
    data: dict[str, Any] = response.json()
    return data


async def calendar_stop_watch(access_token: str, channel_id: str, resource_id: str) -> None:
    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.post(
                f"{CALENDAR_API_BASE}/channels/stop",
                headers=_headers(access_token),
                json={"id": channel_id, "resourceId": resource_id},
                timeout=30.0,
            )

        response = await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)
    response.raise_for_status()


async def calendar_list_events(access_token: str, time_min: datetime, time_max: datetime) -> list[dict[str, Any]]:
    """`singleEvents=true` so Google pre-expands recurring events — no hand-rolled RRULE
    math needed."""
    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.get(
                CALENDAR_EVENTS_BASE,
                headers=_headers(access_token),
                params={
                    "timeMin": time_min.isoformat(),
                    "timeMax": time_max.isoformat(),
                    "singleEvents": "true",
                    "orderBy": "startTime",
                },
                timeout=30.0,
            )

        response = await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)
    response.raise_for_status()
    data: dict[str, Any] = response.json()
    events: list[dict[str, Any]] = data.get("items", [])
    return events


async def calendar_create_event(access_token: str, start: datetime, end: datetime, summary: str) -> str:
    """Insert one timed event on the user's primary calendar; returns the created event's id. The one
    WRITE primitive in this module (the rest read/watch) — used when a Free-Time Scouring suggestion
    is accepted (Feature 1.12). `start`/`end` must be timezone-aware (their offset rides the ISO
    string, so Google places the event at the right instant)."""
    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.post(
                CALENDAR_EVENTS_BASE,
                headers=_headers(access_token),
                json={
                    "summary": summary,
                    "start": {"dateTime": start.isoformat()},
                    "end": {"dateTime": end.isoformat()},
                },
                timeout=30.0,
            )

        response = await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)
    response.raise_for_status()
    data: dict[str, Any] = response.json()
    event_id: str = data["id"]
    return event_id


def calendar_event_origin(event: dict[str, Any]) -> ItemOrigin:
    """Where a task/goal extracted from this event came from (1.17): id, title, start, link."""
    start = event.get("start", {})
    return ItemOrigin(
        kind="calendar",
        ref=event.get("id"),
        label=event.get("summary"),
        occurred_at=start.get("dateTime") or start.get("date"),
        url=event.get("htmlLink"),
    )


def calendar_updated_at(event: dict[str, Any]) -> datetime | None:
    """When the event was last written: what "tomorrow" in its description is relative to."""
    updated = event.get("updated")
    return datetime.fromisoformat(updated) if updated else None


async def calendar_write_event(
    access_token: str, method: str, event_id: str | None, body: dict[str, Any] | None, *, notify: bool
) -> dict[str, Any]:
    """Create (`POST`, no id), change (`PATCH`) or remove (`DELETE`) one event on the primary calendar.
    `notify` makes Google email the guests. Returns the event, or {} after a delete."""
    url = CALENDAR_EVENTS_BASE if event_id is None else f"{CALENDAR_EVENTS_BASE}/{event_id}"
    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.request(
                method,
                url,
                headers=_headers(access_token),
                params={"sendUpdates": "all" if notify else "none"},
                json=body,
                timeout=30.0,
            )

        response = await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)
    response.raise_for_status()
    data: dict[str, Any] = response.json() if response.content else {}
    return data


def capped_title(event: dict[str, Any]) -> str:
    return _cut(str(event.get("summary", "(no title)")), settings.CALENDAR_FIELD_MAX_CHARS)


def capped_guests(guests: list[str]) -> str:
    """Comma-joined, at most CALENDAR_MAX_ATTENDEES, then how many more there are."""
    extra = len(guests) - settings.CALENDAR_MAX_ATTENDEES
    if extra <= 0:
        return ", ".join(guests)
    logger.info(f"Calendar event guest list cut: {extra} left out.")
    return f"{', '.join(guests[: settings.CALENDAR_MAX_ATTENDEES])} +{extra} more"


def _cut(text: str, limit: int) -> str:
    """Cuts at a space where there is one, and logs the count only."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    head = head.rsplit(None, 1)[0] if " " in head else head
    logger.info(f"Calendar event text cut: {len(text) - len(head)} characters left out.")
    return head.rstrip() + "…"


def parse_calendar_event(event: dict[str, Any]) -> str:
    summary = capped_title(event)
    description = _cut(event.get("description", ""), settings.CALENDAR_DESCRIPTION_MAX_CHARS)
    location = _cut(event.get("location", ""), settings.CALENDAR_FIELD_MAX_CHARS)
    start = event.get("start", {}).get("dateTime") or event.get("start", {}).get("date", "")
    end = event.get("end", {}).get("dateTime") or event.get("end", {}).get("date", "")
    attendees = capped_guests([a["email"] for a in event.get("attendees", []) if a.get("email")])

    parts = [f"Event: {summary}", f"When: {start} - {end}"]
    if location:
        parts.append(f"Location: {location}")
    if attendees:
        parts.append(f"Attendees: {attendees}")
    if description:
        parts.append(f"Description: {description}")
    return "\n".join(parts)
