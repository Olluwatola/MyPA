"""Debounced per-conversation memory extraction (Feature 1.10.8).

Replaces the inline, per-turn extraction call in `telegram/jobs.py`: instead of one high-tier
extraction LLM call on every chat message (a 6-message burst = 6 near-identical calls), a single
batch call runs once the conversation goes quiet (idle) or hits a cap, over the turns added since
the conversation's `extracted_through_seq` watermark.

Assistant turns and a few already-covered turns are sent as context ("yes, do that" means nothing on
its own), but memories are only taken from what the **user** said in the new turns. Notion
clarification conversations are never extracted. Input is never cut mid-backlog: a pass takes the
new turns that fit, and the watermark advances only past those.

**The debounce cadence and the ARQ re-enqueue it relies on.** On every stored turn
`process_telegram_message` enqueues this job with the deterministic base id `extract:{cid}` and
`_defer_by=IDLE`; while a run is pending those re-enqueues collapse (ARQ drops an enqueue whose
`_job_id` already has a job key). The function is registered with `keep_result=0` so a *finished*
run leaves no result key to block the next turn's re-arm. When the job fires it checks the cadence
gate against `conversation.last_activity_at` (bumped on every turn, so "any turn resets the timer"
is free): cap hit or idle → extract now; still active and under the cap → re-defer. ARQ deletes a
job's own base key in `finish_job`, so a re-defer under the base id would be clobbered the instant
this run finishes — the re-defer therefore goes out under a **last-activity-keyed** id distinct
from the base one, which survives this run's teardown. Any redundant run that still slips through
is a safe no-op: the watermark leaves no new turns to extract, and the pipeline dedups regardless.

Registered on `core/worker.py`; opens its own DB session via `local_session()`.
"""

import uuid as uuid_pkg
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_access_audits import crud_ai_access_audits
from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...crud.crud_users import crud_users
from ...models.conversation import Conversation
from ...models.message import Message
from ...schemas.ai_access_audit import AiAccessAuditCreateInternal
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ...schemas.conversation import ConversationRead
from ...schemas.item_origin import ItemOrigin
from ...schemas.message import MessageExtractionRead
from ..briefing.schedule import format_moment, user_zone
from ..chat.deletion import conversation_exists, scrub_conversation_origins
from ..config import settings
from ..db.database import local_session
from ..llm.extraction import EXTRACTION_PROMPT_VERSION, ExtractionOutcome, run_memory_extraction_pipeline
from ..llm.service import BudgetExceededError
from ..logger import logging

logger = logging.getLogger(__name__)


def extraction_job_id(conversation_id: uuid_pkg.UUID | str) -> str:
    """Deterministic ARQ base `_job_id`, so each turn's re-enqueue and the backstop cron collapse to
    a single pending extraction per conversation (the debounce)."""
    return f"extract:{conversation_id}"


def _redefer_job_id(conversation: dict[str, Any]) -> str:
    """The id a still-active run re-defers under — keyed to the activity state it is waiting on, and
    distinct from `extraction_job_id` so this run's `finish_job` teardown can't clobber it. A later
    turn moves `last_activity_at`, so the next wait gets a fresh id; a quiet conversation keeps the
    same one (re-defers collapse) until the idle window finally elapses and it extracts."""
    return f"extract:{conversation['id']}:wait:{int(conversation['last_activity_at'].timestamp())}"


async def _load_turns(
    db: AsyncSession, conversation: dict[str, Any], *, order: str, limit: int, **filters: Any
) -> list[dict[str, Any]]:
    result = await crud_messages.get_multi(
        db=db,
        conversation_id=conversation["id"],
        user_id=conversation["user_id"],
        role__in=["user", "assistant"],
        type="text",
        sort_columns="seq",
        sort_orders=order,
        limit=limit,
        schema_to_select=MessageExtractionRead,
        return_total_count=False,
        **filters,
    )
    return result["data"]  # type: ignore[no-any-return]


async def _load_unextracted_turns(db: AsyncSession, conversation: dict[str, Any]) -> list[dict[str, Any]]:
    """The conversation's text turns past the watermark, oldest first, capped at
    `CHAT_EXTRACTION_MAX_MESSAGES` — that cap doubles as the per-call batch size, so a backlog larger
    than the cap is drained over successive runs (each advances the watermark)."""
    watermark = conversation["extracted_through_seq"]
    filters = {} if watermark is None else {"seq__gt": watermark}
    return await _load_turns(db, conversation, order="asc", limit=settings.CHAT_EXTRACTION_MAX_MESSAGES, **filters)


async def _load_context_turns(db: AsyncSession, conversation: dict[str, Any]) -> list[dict[str, Any]]:
    """The last few already-covered turns, oldest first."""
    watermark = conversation["extracted_through_seq"]
    if watermark is None:
        return []
    turns = await _load_turns(
        db, conversation, order="desc", limit=settings.CHAT_EXTRACTION_OVERLAP_MESSAGES, seq__lte=watermark
    )
    return turns[::-1]


def format_chat_input(context: list[dict[str, Any]], new: list[dict[str, Any]], zone: tzinfo = UTC) -> str:
    def lines(turns: list[dict[str, Any]]) -> str:
        return "\n".join(
            f"[{format_moment(turn['created_at'].astimezone(zone))}] {turn['role']}: {turn['content']}"
            for turn in turns
        )

    parts = []
    if context:
        parts.append(
            "Already processed — use only to understand the new turns, extract nothing from these:\n" + lines(context)
        )
    parts.append("New turns — extract only from what the user said here:\n" + lines(new))
    return "\n\n".join(parts)


def _fit_batch(
    context: list[dict[str, Any]], turns: list[dict[str, Any]], zone: tzinfo = UTC
) -> tuple[str, list[dict[str, Any]]]:
    """(input text, the new turns it covers) within the extraction budget. Context gives way first;
    only a single turn that is too big on its own is cut, keeping its end."""
    budget = settings.EXTRACTION_MAX_INPUT_CHARS
    while context and len(format_chat_input(context, [], zone)) > budget // 2:
        context = context[1:]
    taken = len(turns)
    while taken > 1 and len(format_chat_input(context, turns[:taken], zone)) > budget:
        taken -= 1
    batch = turns[:taken]
    content = format_chat_input(context, batch, zone)
    excess = len(content) - budget
    if excess > 0:
        content = format_chat_input([], batch, zone)
        excess = len(content) - budget
        if excess > 0:
            content = format_chat_input([], [{**batch[0], "content": batch[0]["content"][excess:]}], zone)
    return content, batch


def _should_extract_now(conversation: dict[str, Any], turns: list[dict[str, Any]], now: datetime) -> bool:
    """Extract when the chat has gone quiet, or when a cap forces it so a non-stop chat still gets
    extracted: the batch is full, or its oldest unextracted user turn has aged out of the session window."""
    if len(turns) >= settings.CHAT_EXTRACTION_MAX_MESSAGES:
        return True
    oldest = next(turn for turn in turns if turn["role"] == "user")
    if (now - oldest["created_at"]).total_seconds() >= settings.CHAT_EXTRACTION_MAX_SESSION_SECONDS:
        return True
    return bool((now - conversation["last_activity_at"]).total_seconds() >= settings.CHAT_EXTRACTION_IDLE_SECONDS)


async def _advance(db: AsyncSession, conversation: dict[str, Any], seq: int) -> None:
    await crud_conversations.update(db=db, object={"extracted_through_seq": seq}, id=conversation["id"])


async def _extract_and_advance(db: AsyncSession, conversation: dict[str, Any], turns: list[dict[str, Any]]) -> None:
    user = await crud_users.get(db=db, id=conversation["user_id"])
    zone = user_zone(user["timezone"]) if user else ZoneInfo("UTC")
    content, batch = _fit_batch(await _load_context_turns(db, conversation), turns, zone)
    latest = next((turn for turn in reversed(batch) if turn["role"] == "user"), None)
    if latest is None:  # only assistant text fitted: nothing of the user's to extract
        await _advance(db, conversation, batch[-1]["seq"])
        return

    try:
        outcome = await run_memory_extraction_pipeline(
            db=db,
            user_id=conversation["user_id"],
            source_type="conversation",
            source_channel=latest["channel"],
            content=content,
            embed=True,
            origin=ItemOrigin(
                kind="conversation",
                ref=str(conversation["id"]),
                label=conversation["title"],
                occurred_at=latest["created_at"],
                url=f"/chat?c={conversation['id']}",
                message_id=latest["id"],
            ),
            handled=[
                (turn["content"], title)
                for turn in batch
                if turn["role"] == "user"
                for title in turn.get("handled_titles") or []
            ],
        )
    except BudgetExceededError:
        # The watermark holds, so the sweep retries and it runs once the cap resets.
        logger.info(f"Daily token cap reached; extraction deferred for conversation {conversation['id']}.")
        return

    # Advance the watermark only after the pipeline committed its writes — an at-least-once contract:
    # a crash before this re-extracts the same turns next run, and the judging call plus the
    # task/goal near-duplicate dedup keep that from creating dupes.
    if not await conversation_exists(db, conversation["id"]):
        # Deleted while the model was reading it: what was just made keeps no quote of it.
        await scrub_conversation_origins(db, conversation["user_id"], conversation["id"])
        await db.commit()
        await _write_audit_trail(db, conversation, batch, outcome, deleted=True)
        return
    await _advance(db, conversation, batch[-1]["seq"])
    await _write_audit_trail(db, conversation, batch, outcome)
    logger.info(
        f"Conversation extraction ran for {conversation['id']}: {len(batch)} turns, through seq {batch[-1]['seq']}."
    )


async def _write_audit_trail(
    db: AsyncSession,
    conversation: dict[str, Any],
    turns: list[dict[str, Any]],
    outcome: ExtractionOutcome,
    *,
    deleted: bool = False,
) -> None:
    """The two logging services this engine owns (CLAUDE.md four-services mandate), both metadata-only:
    an `ai_decision_log` row (what the engine did — prompt version, turns, counts, superseded ids) and
    an `ai_access_audit` row (what it read — this user's conversation, for extraction). No content."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=conversation["user_id"],
            conversation_id=None if deleted else conversation["id"],
            prompt_version=EXTRACTION_PROMPT_VERSION,
            steps=2 if outcome.judged else 1,  # extraction call, plus the judging call when it ran
            verified=False,  # extraction has no verify pass
            tools=[
                {
                    "engine": "extraction",
                    "turns": len(turns),
                    **outcome.audit_counts(),
                    **outcome.verdicts,
                    "superseded_ids": outcome.superseded_ids,
                }
            ],
        ),
    )
    await crud_ai_access_audits.create(
        db=db,
        object=AiAccessAuditCreateInternal(
            user_id=conversation["user_id"],
            actor="extraction",
            source_type="conversation",
            source_id=conversation["id"],
            purpose="memory_extraction",
        ),
    )


async def run_conversation_extraction(ctx: dict[str, Any], conversation_id: str) -> None:
    """Batch-extract the turns added to one conversation since its `extracted_through_seq`
    watermark in a single extraction call, once the cadence gate says it's time; otherwise re-defer."""
    conv_uuid = uuid_pkg.UUID(conversation_id)
    async with local_session() as db:
        conversation = await crud_conversations.get(db=db, id=conv_uuid, schema_to_select=ConversationRead)
        if conversation is None or conversation["kind"] == "clarification":
            # A clarification reply resolves an existing Notion block, not the user's own new
            # commitments — never extracted (fold #6, same precedent as assistant text).
            return

        turns = await _load_unextracted_turns(db, conversation)
        if not any(turn["role"] == "user" for turn in turns):
            # A full batch of assistant text would otherwise hide the user turns after it for good.
            if len(turns) >= settings.CHAT_EXTRACTION_MAX_MESSAGES:
                await _advance(db, conversation, turns[-1]["seq"])
            return

        now = datetime.now(UTC)
        if _should_extract_now(conversation, turns, now):
            await _extract_and_advance(db, conversation, turns)
        else:
            gap = (now - conversation["last_activity_at"]).total_seconds()
            remaining = max(settings.CHAT_EXTRACTION_IDLE_SECONDS - gap, 1.0)
            await ctx["redis"].enqueue_job(
                "run_conversation_extraction",
                conversation_id,
                _job_id=_redefer_job_id(conversation),
                _defer_by=remaining,
            )


async def _conversations_needing_extraction(db: AsyncSession, cutoff: datetime) -> list[uuid_pkg.UUID]:
    """Non-clarification conversations that have at least one unextracted user `text` turn and whose
    last activity predates `cutoff` (the idle window) — i.e. a quiet conversation whose extraction
    never happened."""
    unextracted = (
        select(Message.id)
        .where(
            Message.conversation_id == Conversation.id,
            Message.role == "user",
            Message.type == "text",
            or_(Conversation.extracted_through_seq.is_(None), Message.seq > Conversation.extracted_through_seq),
        )
        .correlate(Conversation)
        .exists()
    )
    stmt = select(Conversation.id).where(
        Conversation.kind != "clarification", Conversation.last_activity_at < cutoff, unextracted
    )
    result = await db.execute(stmt)
    return [row[0] for row in result.all()]


async def sweep_stale_conversation_extractions(ctx: dict[str, Any]) -> None:
    """Crash backstop (cron): re-enqueue extraction for any conversation whose in-flight idle timer
    was lost to a worker restart. The deterministic base `_job_id` dedups against a still-pending
    timer, so this is a no-op for conversations whose debounce is healthy."""
    cutoff = datetime.now(UTC) - timedelta(seconds=settings.CHAT_EXTRACTION_IDLE_SECONDS)
    async with local_session() as db:
        conversation_ids = await _conversations_needing_extraction(db, cutoff)
    for conversation_id in conversation_ids:
        await ctx["redis"].enqueue_job(
            "run_conversation_extraction", str(conversation_id), _job_id=extraction_job_id(conversation_id)
        )
