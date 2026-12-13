"""Debounced per-conversation memory extraction (Feature 1.10.8).

Replaces the inline, per-turn extraction call in `telegram/jobs.py`: instead of one high-tier
extraction LLM call on every chat message (a 6-message burst = 6 near-identical calls), a single
batch call runs once the conversation goes quiet (idle) or hits a cap, over all the user turns
added since the conversation's `extracted_through_seq` watermark.

Only **user** turns are extracted — assistant text and Notion clarification replies structurally
can't carry the user's own commitments (same precedent the inline call already followed).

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
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_access_audits import crud_ai_access_audits
from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...models.conversation import Conversation
from ...models.message import Message
from ...schemas.ai_access_audit import AiAccessAuditCreateInternal
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ...schemas.conversation import ConversationRead
from ...schemas.item_origin import ItemOrigin
from ...schemas.message import MessageRead
from ..config import settings
from ..db.database import local_session
from ..llm.extraction import EXTRACTION_PROMPT_VERSION, run_memory_extraction_pipeline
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


async def _load_unextracted_user_turns(db: AsyncSession, conversation: dict[str, Any]) -> list[dict[str, Any]]:
    """The conversation's `role='user'`, `type='text'` turns with `seq` past the watermark, oldest
    first, capped at `CHAT_EXTRACTION_MAX_MESSAGES` — that cap doubles as the per-call batch size, so
    a backlog larger than the cap is drained over successive runs (each advances the watermark)."""
    filters: dict[str, Any] = {}
    if conversation["extracted_through_seq"] is not None:
        filters["seq__gt"] = conversation["extracted_through_seq"]
    result = await crud_messages.get_multi(
        db=db,
        conversation_id=conversation["id"],
        user_id=conversation["user_id"],
        role="user",
        type="text",
        sort_columns="seq",
        sort_orders="asc",
        limit=settings.CHAT_EXTRACTION_MAX_MESSAGES,
        schema_to_select=MessageRead,
        return_total_count=False,
        **filters,
    )
    return result["data"]  # type: ignore[no-any-return]


def _should_extract_now(conversation: dict[str, Any], turns: list[dict[str, Any]], now: datetime) -> bool:
    """Extract when the chat has gone quiet, or when a cap forces it so a non-stop chat still gets
    extracted: the batch is full, or its oldest unextracted turn has aged out of the session window."""
    if len(turns) >= settings.CHAT_EXTRACTION_MAX_MESSAGES:
        return True
    if (now - turns[0]["created_at"]).total_seconds() >= settings.CHAT_EXTRACTION_MAX_SESSION_SECONDS:
        return True
    return bool((now - conversation["last_activity_at"]).total_seconds() >= settings.CHAT_EXTRACTION_IDLE_SECONDS)


async def _extract_and_advance(db: AsyncSession, conversation: dict[str, Any], turns: list[dict[str, Any]]) -> None:
    latest = turns[-1]
    content = "\n\n".join(turn["content"] for turn in turns)
    record = await run_memory_extraction_pipeline(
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
    )
    # Advance the watermark only after the pipeline committed its writes — an at-least-once contract:
    # a crash before this re-extracts the same turns next run, and the pipeline's own near-duplicate
    # dedup (source_type="conversation") keeps that from creating dupes.
    await crud_conversations.update(db=db, object={"extracted_through_seq": latest["seq"]}, id=conversation["id"])
    await _write_audit_trail(db, conversation, turns, record)
    logger.info(
        f"Conversation extraction ran for {conversation['id']}: {len(turns)} turns, through seq {latest['seq']}."
    )


async def _write_audit_trail(
    db: AsyncSession, conversation: dict[str, Any], turns: list[dict[str, Any]], record: dict[str, Any]
) -> None:
    """The two logging services this engine owns (CLAUDE.md four-services mandate), both metadata-only:
    an `ai_decision_log` row (what the engine did — prompt version, turns, candidate counts) and an
    `ai_access_audit` row (what it read — this user's conversation, for extraction). No content."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=conversation["user_id"],
            conversation_id=conversation["id"],
            prompt_version=EXTRACTION_PROMPT_VERSION,
            steps=1,  # one batch extraction call (the agent-run "steps" field reused for this engine)
            verified=False,  # extraction has no verify pass
            tools=[
                {
                    "engine": "extraction",
                    "turns": len(turns),
                    "tasks_found": len(record["tasks"]),
                    "goals_found": len(record["goals"]),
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
    """Batch-extract the user turns added to one conversation since its `extracted_through_seq`
    watermark in a single extraction call, once the cadence gate says it's time; otherwise re-defer."""
    conv_uuid = uuid_pkg.UUID(conversation_id)
    async with local_session() as db:
        conversation = await crud_conversations.get(db=db, id=conv_uuid, schema_to_select=ConversationRead)
        if conversation is None or conversation["kind"] == "clarification":
            # A clarification reply resolves an existing Notion block, not the user's own new
            # commitments — never extracted (fold #6, same precedent as assistant text).
            return

        turns = await _load_unextracted_user_turns(db, conversation)
        if not turns:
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
