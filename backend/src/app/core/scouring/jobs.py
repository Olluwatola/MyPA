"""ARQ jobs for Free-Time Scouring (Feature 1.12) — the briefing's twin, triggered by a calendar
gap instead of a daily clock. Registered on core/worker.py. Every job opens its own session via
`local_session()`, the same convention as the other `jobs.py`.

- `enqueue_due_scouring` (cron, every 5 min): one `run_scouring_scan` per scouring-enabled user with
  a live Google calendar connection.
- `run_scouring_scan`: read the lookahead calendar window, find the earliest free gap that bounds on
  a real event and hasn't been suggested yet, offer one task per effort level + Rest, save + deliver.
- `apply_scouring_choice`: on an accepted task option, create the calendar event and link the task.

No LLM anywhere (plan §1 call 2), so no budget/redaction — but a decision-log + access-audit row per
sent suggestion (auditability is a product requirement; core/scouring/audit.py).
"""

import uuid as uuid_pkg
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from arq import ArqRedis
from sqlalchemy import select, true
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_integration_connections import crud_integration_connections
from ...crud.crud_messages import crud_messages
from ...crud.crud_tasks import crud_tasks
from ...crud.crud_telegram_link import crud_telegram_link
from ...crud.crud_users import crud_users
from ...models.integration_connection import IntegrationConnection
from ...models.user import User
from ...schemas.message import FeedOption, MessageCreateInternal, MessageRead, ScouringPayload
from ..briefing.inputs import _load_open_tasks
from ..chat.routing import get_or_create_todays_conversation, on_conversation_selected
from ..config import settings
from ..db.database import local_session
from ..hours import is_available, unavailable_spans
from ..integrations.google_calendar import calendar_create_event, calendar_list_events
from ..integrations.google_scopes import has_scope
from ..integrations.token_refresh import get_valid_access_token
from ..logger import logging
from ..notifications.preferences import telegram_type_enabled
from ..realtime.stream import publish_message
from ..telegram.client import build_inline_keyboard
from ..utils import cache
from .audit import record_scouring_audit
from .candidates import bucket_candidates
from .compose import compose_scouring
from .gaps import free_time_gaps
from .picks import scouring_callback_data

logger = logging.getLogger(__name__)


async def enqueue_due_scouring(ctx: dict[str, Any]) -> None:
    """Cron, every 5 minutes (`unique=True`). Enqueue a scan for each scouring-enabled user with a
    live Google calendar connection — the join skips calendar-less users (a wasted calendar read
    otherwise). No deterministic job id: each tick should scan afresh (the gap dedupe prevents a
    repeat suggestion), so a kept result must never block the next tick. Phase-1 size: a scan per
    such user per tick, same note as enqueue_due_briefings."""
    async with local_session() as db:
        result = await db.execute(
            select(User.id)
            .join(IntegrationConnection, IntegrationConnection.user_id == User.id)
            .where(
                User.scouring_enabled.is_(true()),
                IntegrationConnection.type == "calendar",
                IntegrationConnection.provider == "google",
                IntegrationConnection.revoked_at.is_(None),
            )
        )
        user_ids = [row[0] for row in result.all()]

    for user_id in user_ids:
        try:
            await ctx["redis"].enqueue_job("run_scouring_scan", str(user_id))
        except Exception:
            logger.exception(f"Couldn't enqueue a scouring scan for user {user_id}; skipping.")


async def run_scouring_scan(ctx: dict[str, Any], user_id: str) -> None:
    user_uuid = uuid_pkg.UUID(user_id)
    now = datetime.now(UTC)
    async with local_session() as db:
        user = await crud_users.get(db=db, id=user_uuid)
        # Suggestions are for free time, so none go out while the user is asleep or at work.
        if not user or not user["scouring_enabled"] or not is_available(user, now):
            return
        connection = await crud_integration_connections.get(
            db=db, user_id=user_uuid, type="calendar", provider="google", revoked_at=None
        )
        if not connection:
            return

        window_end = now + timedelta(hours=settings.SCOURING_LOOKAHEAD_HOURS)
        try:
            access_token = await get_valid_access_token(db, connection)
            events = await calendar_list_events(access_token, now, window_end)
        except Exception:
            logger.exception(f"Scouring: couldn't read the calendar for user {user_id}; skipping this tick.")
            return

        # Only gaps that bound on a real upcoming event (not the open-ended run to the horizon): those
        # have a stable end across ticks, so the dedupe key doesn't drift as `now` advances.
        gaps = [
            gap
            for gap in free_time_gaps(
                events,
                now,
                window_end,
                settings.SCOURING_MIN_GAP_MINUTES,
                unavailable_spans(user, now, window_end),
            )
            if gap[1] < window_end
        ]
        gap = await _first_unsuggested_gap(db, user_uuid, gaps)
        if gap is None:
            return
        gap_start, gap_end = gap

        open_tasks, _ = await _load_open_tasks(db, user_uuid, {})
        buckets = bucket_candidates(open_tasks)
        if not any(buckets.values()):
            return  # no task fits any bucket — stay silent rather than nag with only Rest

        content, payload, options = compose_scouring(gap_start, gap_end, buckets)
        row = await _save_scouring(db, user, content, payload, options, now)
        await record_scouring_audit(
            db, user_uuid, row["conversation_id"], gap_start=gap_start, gap_end=gap_end, option_count=len(options)
        )
        # SSE is the second delivery adapter alongside Telegram (PRD §6.4) — additive, best-effort.
        if cache.client is not None:
            await publish_message(cache.client, user_uuid, row)
        await _deliver_scouring_to_telegram(db, ctx["redis"], user, row)


async def _first_unsuggested_gap(
    db: AsyncSession, user_id: uuid_pkg.UUID, gaps: list[tuple[datetime, datetime]]
) -> tuple[datetime, datetime] | None:
    """The earliest gap whose end isn't already in a recent scouring message's payload. Dedupe on the
    gap END (the bounding event's start — stable across ticks), not the start (which drifts with
    `now`). shortcut: query-based dedupe, so an event moved between scans re-suggests its gap; upgrade
    to a keyed scouring_gap row if it bites (plan risk)."""
    recent = await crud_messages.get_multi(
        db=db,
        user_id=user_id,
        type="scouring_suggestion",
        sort_columns="seq",
        sort_orders="desc",
        limit=settings.SCOURING_DEDUPE_LOOKBACK,
        schema_to_select=MessageRead,
        return_total_count=False,
    )
    suggested_ends = {
        message["payload"]["gap_end"]
        for message in recent["data"]  # type: ignore[union-attr]
        if message["payload"] and message["payload"].get("gap_end")
    }
    for gap_start, gap_end in gaps:
        if gap_end.isoformat() not in suggested_ends:
            return gap_start, gap_end
    return None


async def _save_scouring(
    db: AsyncSession,
    user: Mapping[str, Any],
    content: str,
    payload: ScouringPayload,
    options: list[FeedOption],
    now: datetime,
) -> dict[str, Any]:
    """Save the suggestion into today's conversation (the in-app copy), committed before any Telegram
    send so a Telegram failure can't lose it. No one-per-day lock like the briefing — scouring is one
    per gap, guarded by the gap dedupe above, not by a user-row lock."""
    conversation = await get_or_create_todays_conversation(db, {"id": user["id"], "timezone": user["timezone"]}, now)
    row: dict[str, Any] = await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=user["id"],
            conversation_id=conversation["id"],
            role="assistant",
            type="scouring_suggestion",
            channel="in_app",
            content=content,
            payload=payload,
            options=options,
        ),
        schema_to_select=MessageRead,
    )
    return row


async def _deliver_scouring_to_telegram(
    db: AsyncSession, redis: ArqRedis, user: Mapping[str, Any], row: dict[str, Any]
) -> None:
    """Telegram delivery is gated per notification type through the unified preference read
    (Feature 1.13). Snaps the Telegram head to the conversation so a typed reply routes here; one
    button per option (`scr:` callback)."""
    if not telegram_type_enabled(user, "scouring"):
        return
    link = await crud_telegram_link.get(db=db, user_id=user["id"])
    if not link:
        return

    await on_conversation_selected(db, link["id"], row["conversation_id"])
    await db.commit()

    buttons = [
        [(option["label"], scouring_callback_data(row["id"], option["id"]))] for option in row["options"] or []
    ]
    keyboard = build_inline_keyboard(buttons) if buttons else None
    await redis.enqueue_job("send_telegram_message", link["telegram_chat_id"], row["content"], keyboard)


RECONNECT_REPLY = "I couldn't add that to your calendar: please reconnect Google in Settings, then pick again."


async def _say_reconnect(db: AsyncSession, ctx: dict[str, Any], message: Mapping[str, Any]) -> None:
    published = await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=message["user_id"],
            conversation_id=message["conversation_id"],
            role="assistant",
            type="text",
            channel="in_app",
            content=RECONNECT_REPLY,
        ),
        schema_to_select=MessageRead,
    )
    if cache.client is not None:
        await publish_message(cache.client, message["user_id"], published)
    link = await crud_telegram_link.get(db=db, user_id=message["user_id"])
    if link:  # the choice may have been tapped there
        await ctx["redis"].enqueue_job("send_telegram_message", link["telegram_chat_id"], RECONNECT_REPLY, None)


async def apply_scouring_choice(ctx: dict[str, Any], message_id: str) -> None:
    """A task option was accepted: create the calendar event for the gap and link it to the task
    (PRD §5.8.6 — does NOT mark the task done). Idempotent: skips if the task already has a
    `scheduled_event_id`, so a retry can't double-book."""
    async with local_session() as db:
        message = await crud_messages.get(db=db, id=uuid_pkg.UUID(message_id))
        if not message or message["resolved_option_id"] is None:
            return
        payload = message["payload"] or {}
        task_id = (payload.get("option_tasks") or {}).get(message["resolved_option_id"])
        if task_id is None:
            return  # Rest or the ambient wellness line — nothing to create

        task = await crud_tasks.get(db=db, id=uuid_pkg.UUID(str(task_id)), is_deleted=False)
        if not task or task["scheduled_event_id"] is not None:
            return  # task gone, or already scheduled — idempotent

        connection = await crud_integration_connections.get(
            db=db, user_id=message["user_id"], type="calendar", provider="google", revoked_at=None
        )
        if not connection:
            logger.warning(f"Scouring choice for message {message_id}: no calendar connection; can't create the event.")
            return

        # At most an hour, from now if the gap has already started.
        start = max(datetime.fromisoformat(payload["gap_start"]), datetime.now(UTC))
        end = min(datetime.fromisoformat(payload["gap_end"]), start + timedelta(hours=1))
        if end <= start:
            logger.info(f"Scouring choice for message {message_id}: the free time has passed.")
            return
        if not has_scope(connection, "calendar.events"):
            await _say_reconnect(db, ctx, message)
            return
        access_token = await get_valid_access_token(db, connection)
        event_id = await calendar_create_event(access_token, start, end, task["title"])
        await crud_tasks.update(db=db, object={"scheduled_event_id": event_id}, id=task["id"], is_deleted=False)
