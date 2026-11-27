"""ARQ job functions for the Telegram channel — registered on `core/worker.py`'s
`WorkerSettings`. Every job opens its own DB session via `local_session()`, same
convention as `core/integrations/jobs.py`."""

import uuid as uuid_pkg
from datetime import UTC, datetime
from typing import Any

import httpx
from arq import Retry

from ...crud.crud_goals import crud_goals
from ...crud.crud_messages import crud_messages
from ...crud.crud_notion_block_sync import crud_notion_block_sync
from ...crud.crud_telegram_link import crud_telegram_link
from ...crud.crud_users import crud_users
from ...schemas.message import MessageCreateInternal, MessageRead
from ..briefing.context import option_label
from ..briefing.picks import CALLBACK_PREFIX, apply_typed_pick, parse_briefing_callback, record_briefing_pick
from ..chat.routing import on_user_sent, resolve_target_conversation
from ..config import settings
from ..db.database import local_session
from ..integrations.jobs import _retry_delay_seconds
from ..llm.conversation import generate_conversation_reply
from ..llm.extraction import run_memory_extraction_pipeline
from ..llm.notion_clarification_resolution import resolve_clarification_reply
from ..logger import logging
from ..notion.clarification import get_oldest_pending_clarification
from ..notion.persistence import NotionPersistenceAction, persist_notion_block_outcome
from ..utils import cache
from .client import telegram_answer_callback_query, telegram_send_message
from .navigation import NAV_PREFIX, handle_nav_callback

logger = logging.getLogger(__name__)

PROCESSING_LOCK_PREFIX = "telegram_processing_lock"
PROCESSING_LOCK_TTL_SECONDS = 30


async def process_telegram_message(ctx: dict[str, Any], user_id: str, chat_id: int, text: str) -> None:
    """Per-chat lock, not just per-job: two messages fired in quick succession from the
    same chat would otherwise be picked up by two workers, both reading the same 'recent
    history' before either stores its reply — grounding both LLM calls in identical stale
    context and risking replies landing out of order. The lock serializes processing per
    `chat_id`; a blocked attempt defers and retries rather than proceeding.

    `max_tries=5` in core/worker.py exists ONLY to let that lock-contention retry actually
    happen — it does not reopen the door to retrying a genuinely failed turn. The `Retry`
    below is the sole path that raises before any write happens, so it's always safe to
    retry. Anything that fails *after* the lock is held (the DB writes/LLM calls in the
    `try` block further down) still just propagates uncaught, which ARQ does NOT retry
    regardless of `max_tries` — a retry there would re-store a duplicate
    `ConversationMessage` row, re-run extraction (double Task-candidate creation), and
    could send a duplicate reply. A failed turn's natural recovery is the user sending
    another message, not a silent background retry."""
    assert cache.client is not None, "Redis cache client not initialized."
    lock_key = f"{PROCESSING_LOCK_PREFIX}:{chat_id}"
    acquired = await cache.client.set(lock_key, "1", nx=True, ex=PROCESSING_LOCK_TTL_SECONDS)
    if not acquired:
        raise Retry(defer=2)

    try:
        user_uuid = uuid_pkg.UUID(user_id)
        async with local_session() as db:
            pending_clarification = await get_oldest_pending_clarification(db, user_uuid)
            if pending_clarification:
                # A free-text reply to an outstanding Notion "insufficient context"
                # question rides this exact same inbound path (PRD §5.6) — resolved and
                # returned BEFORE the generic extraction+conversation-reply flow below,
                # since this turn isn't a normal conversational message.
                await _resolve_pending_clarification(db, ctx["redis"], chat_id, pending_clarification, text)
                return

            # Which conversation does this message join? The pure resolver reads the Telegram head
            # (active ?? last_messaged) and falls back to today's dated conversation (core/chat/
            # routing.py). `user` is also needed below for a typed briefing pick.
            user = await crud_users.get(db=db, id=user_uuid)
            if not user:
                logger.warning(f"Telegram message for unknown user {user_id}; dropping.")
                return
            link = await crud_telegram_link.get(db=db, telegram_chat_id=chat_id)
            conversation = await resolve_target_conversation(
                db, user, "telegram", telegram_link=link, now_utc=datetime.now(UTC)
            )
            conversation_id = conversation["id"]

            await crud_messages.create(
                db=db,
                object=MessageCreateInternal(
                    user_id=user_uuid,
                    conversation_id=conversation_id,
                    role="user",
                    type="text",
                    channel="telegram",
                    content=text,
                ),
            )  # stored FIRST — even if everything below fails, the raw text isn't lost (Telegram has
            #    no getChatHistory equivalent).
            # The `send` transition: make this conversation the user's last-messaged head and bump its
            # recency, then commit so the head move is durable regardless of any downstream failure.
            await on_user_sent(db, conversation_id, datetime.now(UTC), telegram_link_id=link["id"] if link else None)
            await db.commit()

            try:
                await run_memory_extraction_pipeline(
                    db=db,
                    user_id=user_uuid,
                    source_type="conversation",
                    source_channel="telegram",
                    content=text,
                    embed=True,
                )
            except Exception:
                logger.exception(f"Telegram message extraction failed for user {user_id}; continuing.")
                # A broken extraction call must never prevent the user from getting an actual reply.

            reply = await generate_conversation_reply(db, user_uuid, conversation_id)
            reply_text = reply.text
            if reply.briefing_pick is not None and reply.briefing is not None:
                # A typed answer to today's briefing (decided 2026-10-07). The reply itself is
                # the follow-up; a failed save must never stop the reply going out.
                try:
                    await apply_typed_pick(
                        db,
                        user,
                        reply.briefing,
                        reply.briefing_pick,
                        user_text=text,
                        channel="telegram",
                    )
                except Exception:
                    logger.exception(f"Saving a typed briefing pick failed for user {user_id}; replying anyway.")
                    await db.rollback()

            await crud_messages.create(
                db=db,
                object=MessageCreateInternal(
                    user_id=user_uuid,
                    conversation_id=conversation_id,
                    role="assistant",
                    type="text",
                    channel="telegram",
                    content=reply_text,
                ),
            )  # NOT extracted — matches the precedent of not running extraction on content
            #    that structurally can't contain the user's own commitments.

            await ctx["redis"].enqueue_job("send_telegram_message", chat_id, reply_text)
    finally:
        await cache.client.delete(lock_key)


CLARIFICATION_CONFIRMATION_MESSAGE = "Got it — linked."
GOAL_UNAVAILABLE_MESSAGE = "That goal is no longer available — reply with the goal's name instead."


async def _resolve_pending_clarification(
    db: Any, redis: Any, chat_id: int, pending: dict[str, Any], reply_text: str
) -> None:
    candidate_goals_result = await crud_goals.get_multi(
        db=db,
        user_id=pending["user_id"],
        status="open",
        is_deleted=False,
        limit=settings.NOTION_CLARIFICATION_CANDIDATE_GOAL_LIMIT,
    )
    candidate_goals = [{"id": str(g["id"]), "title": g["title"]} for g in candidate_goals_result["data"]]

    resolution = await resolve_clarification_reply(
        reply_text, candidate_goals, block_summary=pending["notion_block_id"]
    )

    # Only accept a goal id the LLM was actually shown — anything else is treated as "no match".
    shown_goal_ids = {goal["id"] for goal in candidate_goals}
    matched_goal_id = resolution.matched_existing_goal_id
    if matched_goal_id is not None and str(matched_goal_id) not in shown_goal_ids:
        matched_goal_id = None

    actions: list[NotionPersistenceAction] = []
    if matched_goal_id is not None:
        actions.append(NotionPersistenceAction(kind="link", item_type="goal", item_id=matched_goal_id))
    elif resolution.new_item is not None:
        actions.append(
            NotionPersistenceAction(
                kind="create",
                item_type=resolution.new_item.item_type,
                title=resolution.new_item.title,
                description=resolution.new_item.description,
                due_date=resolution.new_item.due_date,
                urgency=resolution.new_item.urgency,
                effort_level=resolution.new_item.effort_level,
                horizon=resolution.new_item.horizon,
                confidence=resolution.new_item.confidence,
            )
        )

    await persist_notion_block_outcome(
        db, pending["user_id"], pending["notion_block_id"], pending["notion_page_id"], reply_text, actions
    )
    await crud_notion_block_sync.update(db=db, object={"clarification_requested_at": None}, id=pending["id"])
    await redis.enqueue_job("send_telegram_message", chat_id, CLARIFICATION_CONFIRMATION_MESSAGE)


BRIEFING_GONE_TOAST = "That briefing is no longer available."
PICK_TOASTS = {
    "not_today": "That briefing is from an earlier day.",
    "invalid_option": "That option isn't on this briefing.",
}


async def _handle_briefing_callback(user_id: str, callback_query_id: str, data: str, redis: Any) -> None:
    """A tap on a morning-briefing direction button (`brf:<feed message id>:<option id>`). The
    answer carries a toast, so it's sent once we know the outcome."""
    parsed = parse_briefing_callback(data)
    if parsed is None:
        await telegram_answer_callback_query(callback_query_id)
        return
    message_id, option_id = parsed
    user_uuid = uuid_pkg.UUID(user_id)

    async with local_session() as db:
        briefing = await crud_messages.get(
            db=db, id=message_id, user_id=user_uuid, type="briefing", schema_to_select=MessageRead
        )
        user = await crud_users.get(db=db, id=user_uuid)
        if not briefing or not user:
            await telegram_answer_callback_query(callback_query_id, BRIEFING_GONE_TOAST)
            return

        outcome = await record_briefing_pick(
            db, user, briefing, option_id=option_id, text=None, channel="telegram", follow_up_queue=redis
        )
        if outcome == "accepted":
            toast = f"Picked: {option_label(briefing, option_id)}"
        elif outcome == "already_answered":
            current = await crud_messages.get(db=db, id=message_id, schema_to_select=MessageRead)
            earlier = option_label(current, current["resolved_option_id"]) if current else None
            toast = f"You already picked: {earlier or 'your own plan'}"
        else:
            toast = PICK_TOASTS[outcome]
    await telegram_answer_callback_query(callback_query_id, toast)


async def process_telegram_callback(
    ctx: dict[str, Any], user_id: str, chat_id: int, callback_query_id: str, data: str
) -> None:
    """Handles an inline-keyboard tap: a morning-briefing direction (Feature 1.10) or a quick
    pick on a Notion clarification question (see
    `core/notion/clarification.py::escalate_insufficient_context`). Every callback is answered
    (clears the tap spinner) — briefing taps with a toast once the outcome is known, everything
    else straight away. Unknown `data` prefixes are a no-op — future-proofs additional
    callback types without erroring."""
    if data.startswith(CALLBACK_PREFIX):
        await _handle_briefing_callback(user_id, callback_query_id, data, ctx["redis"])
        return
    if data.startswith(NAV_PREFIX):
        await handle_nav_callback(ctx, user_id, chat_id, callback_query_id, data)
        return

    await telegram_answer_callback_query(callback_query_id)

    if not data.startswith("notion_goal:"):
        return
    try:
        goal_id = uuid_pkg.UUID(data.removeprefix("notion_goal:"))
    except ValueError:
        return

    user_uuid = uuid_pkg.UUID(user_id)
    async with local_session() as db:
        pending = await get_oldest_pending_clarification(db, user_uuid)
        if not pending:
            return

        # The callback data comes back from the client — only link the user's own goal, and
        # only if it wasn't deleted since the question was sent. Otherwise the question
        # stays pending.
        goal = await crud_goals.get(db=db, id=goal_id, user_id=user_uuid, is_deleted=False)
        if not goal:
            await ctx["redis"].enqueue_job("send_telegram_message", chat_id, GOAL_UNAVAILABLE_MESSAGE)
            return

        actions = [NotionPersistenceAction(kind="link", item_type="goal", item_id=goal_id)]
        block_summary = f"Notion block {pending['notion_block_id']} (clarified via Telegram quick-pick)"
        await persist_notion_block_outcome(
            db, user_uuid, pending["notion_block_id"], pending["notion_page_id"], block_summary, actions
        )
        await crud_notion_block_sync.update(db=db, object={"clarification_requested_at": None}, id=pending["id"])
        await ctx["redis"].enqueue_job("send_telegram_message", chat_id, CLARIFICATION_CONFIRMATION_MESSAGE)


async def send_telegram_message(
    ctx: dict[str, Any], chat_id: int, text: str, reply_markup: dict[str, Any] | None = None
) -> None:
    """Updates `telegram_link`'s channel-health columns on failure/success. If `link` is
    `None` at send time (unlinked mid-flight — rare race), the send still attempts
    best-effort; health-column updates are simply skipped."""
    async with local_session() as db:
        link = await crud_telegram_link.get(db=db, telegram_chat_id=chat_id)
        try:
            await telegram_send_message(chat_id, text, reply_markup)
        except httpx.HTTPError as exc:
            # httpx.HTTPError is the common base of both httpx.HTTPStatusError (a real
            # response with a bad status) and httpx.TransportError (timeout, connection
            # refused, DNS failure — no response at all). Only catching HTTPStatusError
            # left transport failures uncaught, and per this module's own retry
            # convention an uncaught exception is NOT retried by ARQ regardless of
            # max_tries — a transient network blip would silently and permanently drop
            # the reply with no health-column signal either.
            logger.exception(f"send_telegram_message failed for chat {chat_id}")
            if link:
                await crud_telegram_link.update(
                    db=db,
                    object={
                        "consecutive_failure_count": link["consecutive_failure_count"] + 1,
                        "last_failure_at": datetime.now(UTC),
                    },
                    id=link["id"],
                )
            raise Retry(defer=_retry_delay_seconds(ctx.get("job_try", 1))) from exc
        else:
            if link and link["consecutive_failure_count"] != 0:
                await crud_telegram_link.update(
                    db=db, object={"consecutive_failure_count": 0, "last_failure_at": None}, id=link["id"]
                )
