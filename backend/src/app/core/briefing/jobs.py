"""ARQ jobs for the morning briefing (Feature 1.10) — registered on `core/worker.py`. Every job
opens its own DB session via `local_session()`, the same convention as the other `jobs.py`.

- `enqueue_due_briefings` (cron, every 5 min) enqueues one `run_morning_briefing` per due user
  with a deterministic `_job_id` (core/briefing/schedule.py).
- `run_morning_briefing`: re-check due → Notion re-check (first try only, never blocks) →
  gather inputs → one `high` LLM call (none on an empty day) → save under a user-row lock →
  Telegram copy.
- `send_briefing_follow_up`: the short next step after a tapped pick.

One briefing per local day is guarded in the database, not by the job id alone: the final
write locks the user row (`SELECT … FOR UPDATE`) and re-checks `last_briefing_sent_at` in the
same transaction as the insert, so a second worker doing the same user waits, sees the send
and stops. After a failed day (every try's LLM call failed), ARQ keeps the job's result for an
hour, which blocks the same id — so the next attempt comes about an hour later, not every
5 minutes.
"""

import uuid as uuid_pkg
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from arq import ArqRedis, Retry
from sqlalchemy import select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_messages import crud_messages
from ...crud.crud_telegram_link import crud_telegram_link
from ...crud.crud_users import crud_users
from ...models.user import User
from ...schemas.message import BriefingPayload, FeedOption, MessageCreateInternal, MessageRead
from ..chat.routing import get_or_create_todays_conversation, on_conversation_selected
from ..config import settings
from ..db.database import local_session
from ..integrations.jobs import _retry_delay_seconds
from ..llm.briefing import call_briefing_llm, reflect_briefing
from ..llm.chat import generate_chat_reply
from ..llm.context import load_preferences
from ..llm.deadline import TIMEOUTS, chat_deadline, log_timeout
from ..logger import logging
from ..notifications.preferences import telegram_type_enabled
from ..notion.jobs import reconcile_notion_for_user
from ..realtime.stream import publish_message
from ..telegram.client import build_inline_keyboard
from ..utils import cache
from .audit import record_briefing_audit
from .compose import compose_briefing
from .context import option_label
from .corrections import load_briefing_corrections
from .inputs import gather_briefing_inputs, is_empty_day
from .picks import briefing_callback_data, save_follow_up
from .schedule import briefing_job_id, is_briefing_due, local_now_for, sent_today, user_zone

logger = logging.getLogger(__name__)

# The just-in-time Notion re-check has no limit of its own (decided 2026-10-07), but ARQ can't
# safely run a job with no limit at all (its in-progress key lives `max(timeouts) + 10` s), so
# the whole job gets the same 30 minutes as onboarding. A run that goes past it fails without
# saving anything; the scheduler starts it again about an hour later, and that run is faster
# because already-processed Notion blocks stop at the stage-1 timestamp check.
BRIEFING_JOB_TIMEOUT_SECONDS = 1800
BRIEFING_MAX_TRIES = 3
BRIEFING_FOLLOW_UP_MAX_TRIES = 3


async def enqueue_due_briefings(ctx: dict[str, Any]) -> None:
    """Cron, every 5 minutes (`unique=True`, so it runs once per tick across workers). Scans
    every briefing-enabled user each tick — fine at Phase 1 size; move the due check into SQL
    (`AT TIME ZONE`) if the user count ever makes this slow."""
    now = datetime.now(UTC)
    async with local_session() as db:
        result = await db.execute(
            select(User.id, User.timezone, User.briefing_enabled, User.briefing_time, User.last_briefing_sent_at).where(
                User.briefing_enabled.is_(true())
            )
        )
        users = [dict(row) for row in result.mappings().all()]

    for user in users:
        try:
            if not is_briefing_due(user, now):
                continue
            local_date = local_now_for(user, now).date()
            await ctx["redis"].enqueue_job(
                "run_morning_briefing",
                str(user["id"]),
                local_date.isoformat(),
                _job_id=briefing_job_id(user["id"], local_date, user["briefing_time"]),
            )
        except Exception:
            logger.exception(f"Couldn't schedule the briefing for user {user['id']}; skipping.")


async def run_morning_briefing(ctx: dict[str, Any], user_id: str, local_date: str) -> None:
    user_uuid = uuid_pkg.UUID(user_id)
    job_try = ctx.get("job_try", 1)

    # Re-check with fresh settings: the briefing may have been turned off, its time moved
    # later, already sent, or the zone changed (then the local date differs and the cron
    # enqueues the new day's id).
    async with local_session() as db:
        user = await crud_users.get(db=db, id=user_uuid)
    now = datetime.now(UTC)
    if not user or not is_briefing_due(user, now) or local_now_for(user, now).date().isoformat() != local_date:
        return

    if job_try == 1:
        # Own session: a database error halfway through can't leave the briefing's session
        # broken. No timeout around it, and any error just means "use the data we have".
        try:
            async with local_session() as notion_db:
                await reconcile_notion_for_user(notion_db, ctx["redis"], user_uuid)
        except Exception:
            logger.exception(f"Pre-briefing Notion re-check failed for user {user_id}; using existing data.")

    async with local_session() as db:
        inputs = await gather_briefing_inputs(db, user, datetime.now(UTC))
        # The learning inputs (§2): learned preferences (shared N-60 store) + the newest
        # non-invalidated briefing corrections, both bounded, injected into the prompt.
        preferences = (await load_preferences(db, user_uuid))[: settings.BRIEFING_PREFERENCES_LIMIT]
        corrections = await load_briefing_corrections(db, user_uuid)
        try:
            if is_empty_day(inputs):
                draft = None
            else:
                draft = await call_briefing_llm(user_uuid, inputs, preferences, corrections)
                # One self-critique/revise pass over the draft (fix 2) before it's composed.
                draft = await reflect_briefing(user_uuid, inputs, draft, preferences, corrections)
        except Exception as exc:
            logger.exception(f"Briefing LLM call failed for user {user_id} (try {job_try}).")
            raise Retry(defer=_retry_delay_seconds(job_try)) from exc

        content, payload, options = compose_briefing(inputs, draft)
        row = await _save_briefing(db, user_uuid, content, payload, options, datetime.now(UTC))
        if row is None:
            logger.info(f"Briefing for user {user_id} was already sent today by another run; not saving a second.")
            return
        # One decision-log + one access-audit row per briefing (§5). steps = draft + reflection.
        await record_briefing_audit(
            db, user_uuid, row["conversation_id"], steps=2 if draft else 0, verified=draft is not None
        )
        # SSE is the second delivery adapter alongside Telegram (PRD §6.4) — additive, and best-effort
        # (the row is committed; a miss rides the stream's Last-Event-ID replay).
        if cache.client is not None:
            await publish_message(cache.client, user_uuid, row)
        await _deliver_to_telegram(db, ctx["redis"], user, row)


async def _save_briefing(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    content: str,
    payload: BriefingPayload,
    options: list[FeedOption] | None,
    now: datetime,
) -> dict[str, Any] | None:
    """The one-per-local-day guard: lock the user row, re-check, insert, mark sent — one
    transaction. Returns None (nothing written) when today's briefing already exists. The in-app
    copy is committed before anything goes to Telegram, so a Telegram failure can't lose it."""
    locked = (
        await db.execute(select(User.last_briefing_sent_at, User.timezone).where(User.id == user_id).with_for_update())
    ).one()
    if sent_today(locked.last_briefing_sent_at, now.astimezone(user_zone(locked.timezone))):
        await db.rollback()
        return None

    # Same user-row lock is already held above, so get-or-create runs in this transaction; the
    # briefing is the day's conversation's first message (or joins one Telegram already opened).
    conversation = await get_or_create_todays_conversation(db, {"id": user_id, "timezone": locked.timezone}, now)
    row: dict[str, Any] = await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=user_id,
            conversation_id=conversation["id"],
            role="assistant",
            type="briefing",
            channel="in_app",
            content=content,
            payload=payload,
            options=options,
        ),
        schema_to_select=MessageRead,
        commit=False,
    )
    await db.execute(update(User).where(User.id == user_id).values(last_briefing_sent_at=now))
    await db.commit()
    return row


async def _deliver_to_telegram(db: AsyncSession, redis: ArqRedis, user: Mapping[str, Any], row: dict[str, Any]) -> None:
    """Telegram delivery is gated per notification type through the unified preference read
    (Feature 1.13). One button per direction."""
    if not telegram_type_enabled(user, "briefing"):
        return
    link = await crud_telegram_link.get(db=db, user_id=user["id"])
    if not link:
        return

    # Proactive push lands in today's conversation — snap the Telegram head there so the user's
    # reply routes to the briefing's conversation, not wherever they last messaged or were browsing.
    await on_conversation_selected(db, link["id"], row["conversation_id"])
    await db.commit()

    buttons = [
        [(f"{option['id']}. {option['label']}", briefing_callback_data(row["id"], option["id"]))]
        for option in row["options"] or []
    ]
    keyboard = build_inline_keyboard(buttons) if buttons else None
    await redis.enqueue_job("send_telegram_message", link["telegram_chat_id"], row["content"], keyboard)


def fallback_follow_up(briefing: Mapping[str, Any]) -> str:
    """The fixed, non-AI reply when every follow-up try failed — the user always gets one."""
    label = option_label(briefing, briefing["resolved_option_id"])
    if label:
        return f"Got it — {label}. Good luck today."
    return "Got it — I'll keep your plan in mind today."


def tapped_direction_text(briefing: Mapping[str, Any]) -> str:
    """The content a tapped briefing direction contributes as the user's turn (fold #8)."""
    options = briefing["options"] or []
    picked = next((o for o in options if o["id"] == briefing["resolved_option_id"]), None)
    if picked:
        detail = picked.get("detail")
        return f"{picked['label']} — {detail}" if detail else picked["label"]
    return briefing["resolved_text"] or "Let's go with my own plan for today."


async def _record_tap_as_user_turn(db: Any, briefing: Mapping[str, Any]) -> None:
    """Fold #8: a tapped direction becomes the user's turn so the chat agent replies to it the
    same one path a typed reply takes. Threaded to the briefing and idempotent, so a job retry
    never adds a second turn. Not extracted — it's MyPA's own direction, not the user's words."""
    if await crud_messages.exists(db=db, reply_to_id=briefing["id"], role="user"):
        return
    await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=briefing["user_id"],
            conversation_id=briefing["conversation_id"],
            role="user",
            type="text",
            channel=briefing["resolved_channel"],
            content=tapped_direction_text(briefing),
            reply_to_id=briefing["id"],
        ),
    )


async def send_briefing_follow_up(ctx: dict[str, Any], message_id: str) -> None:
    """After a TAPPED pick (the pick itself is already saved). Fold #8 (1.10.7): the tapped
    direction is recorded as the user's turn and the **chat agent** generates the follow-up — the
    same one path a typed reply takes (the old standalone follow-up engine is gone). Idempotent:
    stops if a follow-up for this briefing exists. Sent back on Telegram when the pick came from
    there — not gated by `briefing_telegram_enabled`, since the user just used Telegram. On an
    agent failure it retries, then falls back to a fixed reply so the user always gets one.

    Known gap: a crash between saving the follow-up and enqueueing the Telegram send means a
    retry finds the row and stops, so the Telegram copy is lost (the in-app copy exists). Rare,
    and it only loses a short reply."""
    job_try = ctx.get("job_try", 1)
    async with local_session() as db:
        briefing = await crud_messages.get(db=db, id=uuid_pkg.UUID(message_id))
        if not briefing or briefing["resolved_at"] is None:
            return
        if await crud_messages.exists(db=db, reply_to_id=briefing["id"], role="assistant"):
            return

        await _record_tap_as_user_turn(db, briefing)
        markup = None
        try:
            async with chat_deadline():
                reply = await generate_chat_reply(db, briefing["user_id"], briefing["conversation_id"])
            text, markup = reply.text, reply.reply_markup
        except Exception as exc:
            if job_try < BRIEFING_FOLLOW_UP_MAX_TRIES:
                raise Retry(defer=_retry_delay_seconds(job_try)) from exc
            logger.exception(f"Briefing follow-up agent failed for {message_id}; sending the fixed reply.")
            text = fallback_follow_up(briefing)
            if isinstance(exc, TIMEOUTS):
                await db.rollback()
                await log_timeout(db, briefing["user_id"], briefing["conversation_id"])

        await save_follow_up(db, briefing, text)

        if briefing["resolved_channel"] == "telegram":
            link = await crud_telegram_link.get(db=db, user_id=briefing["user_id"])
            if link:
                await ctx["redis"].enqueue_job("send_telegram_message", link["telegram_chat_id"], text, markup)
