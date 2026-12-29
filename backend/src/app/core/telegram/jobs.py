"""ARQ job functions for the Telegram channel — registered on `core/worker.py`'s
`WorkerSettings`. Every job opens its own DB session via `local_session()`, same
convention as `core/integrations/jobs.py`."""

import uuid as uuid_pkg
from datetime import UTC, datetime
from typing import Any

import httpx
from arq import Retry

from ...crud.crud_agent_runs import crud_agent_runs
from ...crud.crud_messages import crud_messages
from ...crud.crud_telegram_link import crud_telegram_link
from ...crud.crud_tool_grants import crud_tool_grants
from ...crud.crud_users import crud_users
from ...schemas.agent_run import AgentRunCreateInternal, AgentRunRead
from ...schemas.message import MessageChannel, MessageCreateInternal, MessageRead
from ...schemas.tool_grant import ToolGrantCreateInternal
from ..briefing.context import option_label
from ..briefing.picks import CALLBACK_PREFIX, apply_typed_pick, parse_briefing_callback, record_briefing_pick
from ..chat.deletion import conversation_exists
from ..chat.jobs import FAILED_REPLY
from ..chat.routing import on_user_sent, resolve_target_conversation
from ..config import settings
from ..db.database import local_session
from ..feed.resolution import resolve_message
from ..integrations.jobs import _retry_delay_seconds
from ..llm.agent import AgentResult, AgentSuspended, resume_agent
from ..llm.agent_notion_tools import tools_for_chat
from ..llm.agent_tools import mark_handled
from ..llm.approvals import answer_confirmation, answer_typed
from ..llm.chat import (
    AGENT_CONFIRM_PREFIX,
    ASK_CALLBACK_PREFIX,
    bind_turn_origin,
    confirmation_keyboard,
    generate_chat_reply,
    load_tool_grants,
    post_confirmation,
    post_interrupt,
    record_agent_decision,
    today_message,
)
from ..llm.conversation import ConversationReply
from ..llm.deadline import TIMEOUT_REPLY, TIMEOUTS, chat_deadline, log_timeout
from ..llm.service import BudgetExceededError
from ..logger import logging
from ..memory.extraction_jobs import extraction_job_id
from ..realtime.stream import publish_message
from ..scouring.picks import CALLBACK_PREFIX as SCOURING_CALLBACK_PREFIX
from ..scouring.picks import parse_scouring_callback, record_scouring_pick
from ..utils import cache
from .client import telegram_answer_callback_query, telegram_clear_buttons, telegram_send_message
from .navigation import NAV_PREFIX, handle_nav_callback

logger = logging.getLogger(__name__)

PROCESSING_LOCK_PREFIX = "telegram_processing_lock"
# Outlives the longest turn (the job timeout); the lock is released as soon as a turn ends.
PROCESSING_LOCK_TTL_SECONDS = 600
PROCESSING_RETRY_SECONDS = 5
# Enough tries to wait out a whole turn, so a message sent meanwhile is never dropped.
PROCESSING_MAX_TRIES = PROCESSING_LOCK_TTL_SECONDS // PROCESSING_RETRY_SECONDS + 5

# Per-run accumulated multi-select interrupt choices (Feature 1.11), cleared on Done.
ASK_SELECTION_PREFIX = "telegram_ask_selection"
ASK_SELECTION_TTL_SECONDS = 3600


async def process_telegram_message(ctx: dict[str, Any], user_id: str, chat_id: int, text: str) -> None:
    """Per-chat lock, not just per-job: two messages fired in quick succession from the
    same chat would otherwise be picked up by two workers, both reading the same 'recent
    history' before either stores its reply — grounding both LLM calls in identical stale
    context and risking replies landing out of order. The lock serializes processing per
    `chat_id`; a blocked attempt defers and retries rather than proceeding.

    `PROCESSING_MAX_TRIES` in core/worker.py exists ONLY to let that lock-contention retry actually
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
        # shortcut: waiting messages are not strictly first-in; queue per chat if order ever matters.
        raise Retry(defer=PROCESSING_RETRY_SECONDS)

    try:
        user_uuid = uuid_pkg.UUID(user_id)
        async with local_session() as db:
            # Which conversation does this message join? The pure resolver reads the Telegram head
            # (active ?? last_messaged) and falls back to today's dated conversation (core/chat/
            # routing.py). A Notion clarification chat is the active head, so a reply to it routes
            # here like any other turn (fold #6 — no special resolver path any more). `user` is also
            # needed below for a typed briefing pick.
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

            # A pending `ask_user` interrupt on this conversation short-circuits normal chat: the
            # typed text IS the free-text answer, not a new turn (Feature 1.11). The run's own
            # awaiting_answer->running claim makes a racing tap/type idempotent.
            pending_ask = await crud_agent_runs.get(
                db=db,
                user_id=user_uuid,
                conversation_id=conversation_id,
                status="awaiting_answer",
                schema_to_select=AgentRunRead,
            )
            if pending_ask is not None:
                await ctx["redis"].enqueue_job(
                    "resume_agent_ask", user_id, chat_id, str(pending_ask["id"]), None, text
                )
                return

            # Memory extraction is no longer inline (Feature 1.10.8): this turn just (re)arms the
            # per-conversation debounce timer, and a single batch call extracts the new user turns
            # once the chat goes quiet or hits a cap. A clarification reply resolves an existing
            # Notion block, not the user's own new commitments, so it's never extracted (fold #6 —
            # same precedent as assistant messages). The job itself also skips clarification, so this
            # gate only avoids a pointless enqueue.
            if conversation["kind"] != "clarification":
                await ctx["redis"].enqueue_job(
                    "run_conversation_extraction",
                    str(conversation_id),
                    _job_id=extraction_job_id(conversation_id),
                    _defer_by=settings.CHAT_EXTRACTION_IDLE_SECONDS,
                )

            if await answer_typed(
                db, user_uuid, conversation_id, text, channel="telegram", queue=ctx["redis"], chat_id=chat_id
            ):
                return  # the resumed run sends the reply

            try:
                async with chat_deadline():
                    reply = await generate_chat_reply(db, user_uuid, conversation_id)
            except BudgetExceededError:
                # Daily token cap hit mid-turn (Feature 1.10.10.a). Reply with a fixed message —
                # same fixed-reply-fallback shape as the briefing-pick catch below.
                logger.info(f"User {user_id} hit the daily token cap; sending the fixed limit reply.")
                reply = ConversationReply(text=DAILY_LIMIT_REPLY)
            except TIMEOUTS:
                logger.warning(f"Telegram reply for user {user_id} took too long.")
                await db.rollback()
                await log_timeout(db, user_uuid, conversation_id)
                reply = ConversationReply(text=TIMEOUT_REPLY)
            except Exception:
                logger.exception(f"Telegram reply failed for user {user_id}; sending the fixed failure reply.")
                await db.rollback()
                reply = ConversationReply(text=FAILED_REPLY)
            if not await conversation_exists(db, conversation_id):
                return
            reply_text = reply.text
            if reply.briefing_pick is not None and reply.briefing is not None:
                # A typed answer to today's briefing (decided 2026-10-07). The reply itself is
                # the follow-up; a failed save must never stop the reply going out.
                try:
                    async with chat_deadline():
                        rule = await apply_typed_pick(
                            db,
                            user,
                            reply.briefing,
                            reply.briefing_pick,
                            user_text=text,
                            channel="telegram",
                        )
                    if rule:
                        reply_text += f"\n\nSaved for future briefings: “{rule}” Say “forget that rule” to drop it."
                except Exception:
                    logger.exception(f"Saving a typed briefing pick failed for user {user_id}; replying anyway.")
                    await db.rollback()

            # An `ask_user` interrupt reply already stored its typed `interrupt` message (Feature
            # 1.11), so don't store a duplicate plain-text copy — just send its question + keyboard.
            if not reply.interrupt:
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

            # `reply_markup` is set when the agent needs the user to confirm a write (a confirm
            # keyboard) or to answer an `ask_user` interrupt (an ask keyboard); the taps resume the
            # run via process_telegram_callback.
            await ctx["redis"].enqueue_job("send_telegram_message", chat_id, reply_text, reply.reply_markup)
    finally:
        await cache.client.delete(lock_key)


DAILY_LIMIT_REPLY = "You've reached today's AI usage limit. Please try again tomorrow."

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


SCOURING_GONE_TOAST = "That suggestion is no longer available."


def _scouring_toast(message: dict[str, Any], option_id: str, outcome: str) -> str:
    if outcome == "already_answered":
        return "You already answered this one."
    if outcome == "invalid_option":
        return "That option isn't available."
    label = next((o["label"] for o in message["options"] or [] if o["id"] == option_id), None)
    is_task = (message["payload"] or {}).get("option_tasks", {}).get(option_id) is not None
    return f"Scheduled: {label}" if is_task and label else "Enjoy the break."


async def _handle_scouring_callback(user_id: str, callback_query_id: str, data: str, redis: Any) -> None:
    """A tap on a Free-Time Scouring suggestion (`scr:<message id>:<option id>`, Feature 1.12). A task
    option resolves the message and enqueues the calendar write; Rest just resolves."""
    parsed = parse_scouring_callback(data)
    if parsed is None:
        await telegram_answer_callback_query(callback_query_id)
        return
    message_id, option_id = parsed
    user_uuid = uuid_pkg.UUID(user_id)

    async with local_session() as db:
        message = await crud_messages.get(
            db=db, id=message_id, user_id=user_uuid, type="scouring_suggestion", schema_to_select=MessageRead
        )
        if not message:
            await telegram_answer_callback_query(callback_query_id, SCOURING_GONE_TOAST)
            return
        outcome = await record_scouring_pick(
            db, user_uuid, message, option_id=option_id, channel="telegram", apply_queue=redis
        )
    await telegram_answer_callback_query(callback_query_id, _scouring_toast(message, option_id, outcome))


async def process_telegram_callback(
    ctx: dict[str, Any], user_id: str, chat_id: int, callback_query_id: str, data: str, message_id: int | None = None
) -> None:
    """Handles an inline-keyboard tap: a morning-briefing direction (Feature 1.10), a write-confirm
    (slice 5), or conversation navigation (1.10.5). Every callback is answered (clears the tap
    spinner) — briefing taps with a toast once the outcome is known, everything else straight away.
    Unknown `data` prefixes are a no-op — future-proofs additional callback types without erroring.
    (The old Notion-clarification goal quick-pick is gone — clarification is a conversation now, #6.)"""
    if data.startswith(CALLBACK_PREFIX):
        await _handle_briefing_callback(user_id, callback_query_id, data, ctx["redis"])
        return
    if data.startswith(SCOURING_CALLBACK_PREFIX):
        await _handle_scouring_callback(user_id, callback_query_id, data, ctx["redis"])
        return
    if data.startswith(ASK_CALLBACK_PREFIX):
        await _handle_agent_ask(ctx, user_id, chat_id, callback_query_id, data)
        return
    if data.startswith(AGENT_CONFIRM_PREFIX):
        await _handle_agent_confirm(ctx, user_id, chat_id, callback_query_id, data)
        if message_id is not None:
            try:
                await telegram_clear_buttons(chat_id, message_id)
            except httpx.HTTPError:
                logger.warning(f"Couldn't clear the buttons in chat {chat_id}.")
        return
    if data.startswith(NAV_PREFIX):
        await handle_nav_callback(ctx, user_id, chat_id, callback_query_id, data)
        return

    await telegram_answer_callback_query(callback_query_id)


AGENT_CONFIRM_TOASTS = {"y": "On it…", "a": "Always — on it…", "n": "Okay, skipping that."}


CONFIRM_OUTCOME_TOASTS = {
    "expired": "That request expired.",
    "already_answered": "You already answered this one.",
    "invalid": "That option isn't available.",
}


def _parse_agent_confirm(data: str) -> tuple[uuid_pkg.UUID, str] | None:
    """`agr:<agent_run id>:<y|n|a>`."""
    run_part, _, decision = data.removeprefix(AGENT_CONFIRM_PREFIX).rpartition(":")
    if decision not in ("y", "n", "a"):
        return None
    try:
        return uuid_pkg.UUID(run_part), decision
    except ValueError:
        return None


async def _handle_agent_confirm(
    ctx: dict[str, Any], user_id: str, chat_id: int, callback_query_id: str, data: str
) -> None:
    """A tap on a write-confirm keyboard. The resume runs the LLM loop (slow), so it is handed to
    its own job rather than run inline on the callback — the tap only claims the run here."""
    parsed = _parse_agent_confirm(data)
    if parsed is None:
        await telegram_answer_callback_query(callback_query_id)
        return
    run_id, decision = parsed
    async with local_session() as db:
        outcome = await answer_confirmation(
            db,
            uuid_pkg.UUID(user_id),
            run_id,
            option_id=decision,
            channel="telegram",
            queue=ctx["redis"],
            chat_id=chat_id,
        )
    toast = AGENT_CONFIRM_TOASTS[decision] if outcome == "accepted" else CONFIRM_OUTCOME_TOASTS[outcome]
    await telegram_answer_callback_query(callback_query_id, toast)


def _parse_agent_ask(data: str) -> tuple[uuid_pkg.UUID, str] | None:
    """`agi:<agent_run id>:<rest>` — rest is an option id (single), 'tog:<id>' or 'done' (multi)."""
    run_part, _, rest = data.removeprefix(ASK_CALLBACK_PREFIX).partition(":")
    if not rest:
        return None
    try:
        return uuid_pkg.UUID(run_part), rest
    except ValueError:
        return None


async def _handle_agent_ask(
    ctx: dict[str, Any], user_id: str, chat_id: int, callback_query_id: str, data: str
) -> None:
    """A tap on an `ask_user` interrupt keyboard (Feature 1.11). Single-answer: the tap carries the
    chosen option id, handed to the resume job. Multi-select toggles/Done are handled in
    `_handle_agent_ask_multi`."""
    parsed = _parse_agent_ask(data)
    if parsed is None:
        await telegram_answer_callback_query(callback_query_id)
        return
    run_id, rest = parsed
    if rest.startswith("tog:") or rest == "done":
        await _handle_agent_ask_multi(ctx, user_id, chat_id, callback_query_id, run_id, rest)
        return
    async with local_session() as db:
        if await _newest_question(db, run_id) is None:  # the chat was deleted
            await telegram_answer_callback_query(callback_query_id, CONFIRM_OUTCOME_TOASTS["expired"])
            return
    await telegram_answer_callback_query(callback_query_id, "Got it…")
    await ctx["redis"].enqueue_job("resume_agent_ask", user_id, chat_id, str(run_id), [rest], None)


async def _handle_agent_ask_multi(
    ctx: dict[str, Any], user_id: str, chat_id: int, callback_query_id: str, run_id: uuid_pkg.UUID, rest: str
) -> None:
    """Multi-select interrupt (Feature 1.11). A toggle (`tog:<id>`) flips that option in a per-run
    Redis selection set; Done resumes the run with the picked labels. The toggle's feedback is the
    callback toast listing the current selection (shortcut: the Telegram message id isn't persisted,
    so the keyboard isn't re-rendered with a ✓ — upgrade by storing the sent message id if wanted).
    Typing free text while pending answers it instead (process_telegram_message)."""
    assert cache.client is not None, "Redis cache client not initialized."
    sel_key = f"{ASK_SELECTION_PREFIX}:{run_id}"
    async with local_session() as db:
        message = await _newest_question(db, run_id)
    if rest == "done":
        selected = sorted(await cache.client.smembers(sel_key))
        await cache.client.delete(sel_key)
        if message is not None and message["type"] == "task_confirmation":
            async with local_session() as db:
                outcome = await answer_confirmation(
                    db,
                    uuid_pkg.UUID(user_id),
                    run_id,
                    option_ids=selected,
                    channel="telegram",
                    queue=ctx["redis"],
                    chat_id=chat_id,
                )
            toast = "Got it…" if outcome == "accepted" else CONFIRM_OUTCOME_TOASTS[outcome]
            await telegram_answer_callback_query(callback_query_id, toast)
            return
        await telegram_answer_callback_query(callback_query_id, "Got it…")
        await ctx["redis"].enqueue_job("resume_agent_ask", user_id, chat_id, str(run_id), selected, None)
        return

    option_id = rest.removeprefix("tog:")
    if message is None or message["resolved_at"] is not None:
        await telegram_answer_callback_query(callback_query_id)
        return
    labels = {o["id"]: o["label"] for o in (message["options"] or [])}
    if option_id not in labels:
        await telegram_answer_callback_query(callback_query_id)
        return
    if await cache.client.sismember(sel_key, option_id):
        await cache.client.srem(sel_key, option_id)
    else:
        await cache.client.sadd(sel_key, option_id)
    await cache.client.expire(sel_key, ASK_SELECTION_TTL_SECONDS)
    current = await cache.client.smembers(sel_key)
    chosen = ", ".join(labels[i] for i in labels if i in current) or "nothing yet"
    await telegram_answer_callback_query(callback_query_id, f"Selected: {chosen}. Tap Done when finished.")


async def _grant_tool(db: Any, user_id: uuid_pkg.UUID, tool_name: str) -> None:
    """Idempotent — `UNIQUE(user_id, tool_name)` also guards it, but checking first avoids a
    noisy integrity error when "Always" is tapped twice for the same tool."""
    existing = await crud_tool_grants.get(db=db, user_id=user_id, tool_name=tool_name)
    if not existing:
        await crud_tool_grants.create(db=db, object=ToolGrantCreateInternal(user_id=user_id, tool_name=tool_name))


RESUME_FAILED_REPLY = "Something went wrong after you approved. Check before asking again."


async def resume_agent_run(
    ctx: dict[str, Any], user_id: str, chat_id: int | None, run_id: str, decision: str,
    picks: list[str] | None = None,
) -> None:
    """Resume a suspended agent run after its confirmation was answered (plan §3.1): execute or skip
    the pending write and continue the loop. `answer_confirmation` has already claimed the run
    (`running`). `picks` are the ticked option ids of a pick-several question."""
    user_uuid = uuid_pkg.UUID(user_id)
    run_uuid = uuid_pkg.UUID(run_id)
    async with local_session() as db:
        run = await crud_agent_runs.get(db=db, id=run_uuid, user_id=user_uuid, schema_to_select=AgentRunRead)
        if not run or run["status"] != "running":
            return
        try:
            async with chat_deadline():
                await _resume_confirmed(ctx, db, user_uuid, chat_id, run, decision, picks)
        except Exception as exc:
            # The write may or may not have happened; say so instead of going quiet.
            await _give_up_on_run(ctx, db, user_uuid, chat_id, run, exc, RESUME_FAILED_REPLY)


async def _give_up_on_run(
    ctx: dict[str, Any],
    db: Any,
    user_uuid: uuid_pkg.UUID,
    chat_id: int | None,
    run: dict[str, Any],
    exc: Exception,
    failed_reply: str,
) -> None:
    """Closes a run whose resume failed or ran out of time, and tells the user."""
    logger.error(f"Resuming agent run {run['id']} failed", exc_info=exc)
    await db.rollback()
    timed_out = isinstance(exc, TIMEOUTS)
    if timed_out:
        await log_timeout(db, user_uuid, run["conversation_id"])
    await _persist_and_send_outcome(
        ctx, db, user_uuid, chat_id, run["id"], run["conversation_id"],
        AgentResult(text=TIMEOUT_REPLY if timed_out else failed_reply, steps=0),
    )


async def _resume_confirmed(
    ctx: dict[str, Any],
    db: Any,
    user_uuid: uuid_pkg.UUID,
    chat_id: int | None,
    run: dict[str, Any],
    decision: str,
    picks: list[str] | None,
) -> None:
    state = run["state"]
    conversation_id = run["conversation_id"]
    call = state["remaining_calls"][0]
    if picks:
        ids = call["arguments"]["ids"]
        call["arguments"]["ids"] = [ids[int(pick) - 1] for pick in picks]
    grants = await load_tool_grants(db, user_uuid)
    if decision == "a":
        await _grant_tool(db, user_uuid, call["name"])
        await db.commit()
        grants = grants | {call["name"]}

    await bind_turn_origin(db, user_uuid, conversation_id, state.get("message_id"))
    if decision == "n":
        await mark_handled(db, call["name"], call.get("arguments") or {})
    outcome = await resume_agent(
        db,
        user_uuid,
        state,
        await tools_for_chat(db, user_uuid, conversation_id),
        grants,
        decision="skip" if decision == "n" else "run",
        today=await today_message(db, user_uuid),
        enforce_cap=False,  # the user approved it, so the action runs and is reported
    )
    if isinstance(outcome, AgentSuspended) and state.get("message_id"):
        outcome.state["message_id"] = state["message_id"]
    await _persist_and_send_outcome(ctx, db, user_uuid, chat_id, run["id"], conversation_id, outcome)


async def _persist_and_send_outcome(
    ctx: dict[str, Any],
    db: Any,
    user_uuid: uuid_pkg.UUID,
    chat_id: int | None,
    run_uuid: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    outcome: AgentResult | AgentSuspended,
) -> None:
    """Shared tail for both resume paths (confirm and ask): persist the run's new state and deliver the
    reply by the answer's channel. `chat_id is None` means the answer came in-app → deliver over SSE
    only; a real `chat_id` means Telegram → send there (SSE is additive but there's no in-app window to
    nudge for a Telegram-answered run, so it's published either way and the client dedupes). A
    re-suspension re-persists and re-prompts (a confirm keyboard, or a fresh interrupt message + ask
    keyboard — for an ask, the typed message IS the record, so no plain-text copy); a completed run is
    logged and its text stored + sent."""
    if not await conversation_exists(db, conversation_id):
        return  # deleted while the run was resuming
    deliver_channel: MessageChannel = "telegram" if chat_id is not None else "in_app"
    published: dict[str, Any] | None = None
    if isinstance(outcome, AgentSuspended):
        if outcome.kind == "ask":
            await crud_agent_runs.update(
                db=db, object={"status": "awaiting_answer", "state": outcome.state}, id=run_uuid
            )
            markup = await post_interrupt(db, user_uuid, conversation_id, run_uuid, outcome, channel=deliver_channel)
            text, store_text = outcome.question, False
            published = await _newest_interrupt_message(db, run_uuid)
        else:
            # A new run per question, so a button from an earlier one can't approve this write.
            await mark_handled(db, outcome.tool_name, outcome.arguments)
            await crud_agent_runs.update(db=db, object={"status": "done"}, id=run_uuid)
            run: Any = await crud_agent_runs.create(
                db=db,
                object=AgentRunCreateInternal(
                    user_id=user_uuid,
                    conversation_id=conversation_id,
                    status="awaiting_confirmation",
                    state=outcome.state,
                ),
                schema_to_select=AgentRunRead,
            )
            published = await post_confirmation(
                db, user_uuid, conversation_id, run["id"], outcome, deliver_channel
            )
            text, markup, store_text = outcome.label, confirmation_keyboard(run["id"], outcome), False
    else:
        await crud_agent_runs.update(db=db, object={"status": "done"}, id=run_uuid)
        await record_agent_decision(db, user_uuid, conversation_id, outcome)
        text, markup, store_text = outcome.text, None, True

    if store_text:
        published = await crud_messages.create(
            db=db,
            object=MessageCreateInternal(
                user_id=user_uuid,
                conversation_id=conversation_id,
                role="assistant",
                type="text",
                channel=deliver_channel,
                content=text,
            ),
            schema_to_select=MessageRead,
        )
    await db.commit()

    if published is not None and cache.client is not None:
        await publish_message(cache.client, user_uuid, published)
    if chat_id is not None:
        await ctx["redis"].enqueue_job("send_telegram_message", chat_id, text, markup)


async def _newest_question(db: Any, run_uuid: uuid_pkg.UUID) -> dict[str, Any] | None:
    """The latest question a run asked: an `ask` interrupt or a write confirmation."""
    result = await crud_messages.get_multi(
        db=db,
        agent_run_id=run_uuid,
        type__in=["interrupt", "task_confirmation"],
        sort_columns="seq",
        sort_orders="desc",
        limit=1,
        schema_to_select=MessageRead,
        return_total_count=False,
    )
    rows: Any = result["data"]
    return rows[0] if rows else None


async def _newest_interrupt_message(db: Any, run_uuid: uuid_pkg.UUID) -> dict[str, Any] | None:
    """The interrupt message `post_interrupt` just stored for this run (newest, since a re-suspension
    appends a fresh one) — fetched to publish, as `post_interrupt` returns the keyboard, not the row."""
    result = await crud_messages.get_multi(
        db=db,
        agent_run_id=run_uuid,
        type="interrupt",
        sort_columns="seq",
        sort_orders="desc",
        limit=1,
        schema_to_select=MessageRead,
        return_total_count=False,
    )
    rows = result["data"]
    return rows[0] if rows else None  # type: ignore[index,return-value]


def _ask_answer(message: dict[str, Any], option_ids: list[str] | None, text: str | None) -> str | list[str]:
    """Map the chosen option ids back to their labels and compose the answer the agent sees. Single:
    one string (the label, or the free text). Multi: the checked labels plus the free text if added
    (§1 compose rule)."""
    labels = {o["id"]: o["label"] for o in (message["options"] or [])}
    chosen = [labels[oid] for oid in (option_ids or []) if oid in labels]
    if (message["payload"] or {}).get("multiselect"):
        return chosen + ([text] if text else [])
    return chosen[0] if chosen else (text or "")


async def resume_agent_ask(
    ctx: dict[str, Any],
    user_id: str,
    chat_id: int | None,
    run_id: str,
    option_ids: list[str] | None,
    text: str | None,
) -> None:
    """Resume a suspended run after the user answers an `ask_user` interrupt (Feature 1.11), by tap
    (option ids) or by typing (free text). `chat_id is None` is an in-app answer — the resume delivers
    over SSE, not Telegram (Feature Fb), so an in-app-only user can use interrupts. Claiming the run
    (`awaiting_answer` -> `running`) makes a second answer a no-op; the interrupt message is resolved
    so the UI shows what was chosen."""
    user_uuid = uuid_pkg.UUID(user_id)
    run_uuid = uuid_pkg.UUID(run_id)
    async with local_session() as db:
        run = await crud_agent_runs.get(db=db, id=run_uuid, user_id=user_uuid, schema_to_select=AgentRunRead)
        if not run or run["status"] != "awaiting_answer":
            return  # already answered, or the run is gone — idempotent
        await crud_agent_runs.update(db=db, object={"status": "running"}, id=run_uuid)

        message = await crud_messages.get(
            db=db, agent_run_id=run_uuid, type="interrupt", schema_to_select=MessageRead
        )
        if message is None:
            await db.commit()
            return
        answer = _ask_answer(message, option_ids, text)
        multiselect = bool((message["payload"] or {}).get("multiselect"))
        await resolve_message(
            db,
            message["id"],
            user_uuid,
            option_id=(option_ids[0] if option_ids and not multiselect else None),
            option_ids=(option_ids if multiselect else None),
            text=text,
            channel="telegram" if chat_id is not None else "in_app",
        )
        await db.commit()

        try:
            async with chat_deadline():
                grants = await load_tool_grants(db, user_uuid)
                message_id = run["state"].get("message_id")
                await bind_turn_origin(db, user_uuid, run["conversation_id"], message_id)
                outcome = await resume_agent(
                    db,
                    user_uuid,
                    run["state"],
                    await tools_for_chat(db, user_uuid, run["conversation_id"]),
                    grants,
                    answer=answer,
                    today=await today_message(db, user_uuid),
                )
                if isinstance(outcome, AgentSuspended):
                    if message_id:
                        outcome.state["message_id"] = message_id
                    if outcome.kind == "confirm" and chat_id is not None:
                        await mark_handled(db, outcome.tool_name, outcome.arguments)
                await _persist_and_send_outcome(ctx, db, user_uuid, chat_id, run_uuid, run["conversation_id"], outcome)
        except Exception as exc:
            await _give_up_on_run(ctx, db, user_uuid, chat_id, run, exc, FAILED_REPLY)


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
