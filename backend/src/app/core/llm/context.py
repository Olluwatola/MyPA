"""The context-assembly pipeline that feeds the agent its messages (plan §4).

Two explicit tiers: the memory store stays the "important facts" tier (retrieved by the
caller via `search_similar_memories`, never summarized); only conversational turns are
budget-trimmed and summarized here. Token counts use a char/4 estimate, so budgets are
approximate.

Built standalone this slice (3); the chat wiring (slice 4) composes these pieces with the
reused memory/goals/briefing context into the agent's initial messages.
"""

import uuid as uuid_pkg
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...models.memory_extraction_record import MemoryExtractionRecord
from ...schemas.message import MessageRead
from ..config import settings
from . import service
from .provider import LlmMessage


def estimate_tokens(text: str) -> int:
    # shortcut: char/4 token estimate, swap for a real tokenizer if budgets must be exact.
    return len(text) // 4 + 1


@dataclass(frozen=True)
class AssembledHistory:
    summary: str | None  # running summary of turns older than the tail (None if nothing folded yet)
    tail: list[dict[str, Any]]  # the verbatim recent turns, chronological


SUMMARY_SYSTEM_PROMPT = (
    "You maintain a running summary of a chat between a user and their personal assistant. Fold the "
    "new older turns into the existing summary. Keep it factual and compact — names, decisions, open "
    "threads, preferences — and drop pleasantries. Return only the updated summary."
)

CLAMP_SYSTEM_PROMPT = (
    "Summarize the middle of this text in one or two sentences; its start and end are kept verbatim "
    "around your summary. Return only the summary of the middle."
)


async def _complete_text(system_prompt: str, content: str, user_id: uuid_pkg.UUID) -> str:
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    result = await service.llm_service.complete(
        tier="low",
        messages=[LlmMessage(role="system", content=system_prompt), LlmMessage(role="user", content=content)],
        user_id=user_id,
        call_type="conversation",  # context summaries serve the conversational reply
    )
    return result.text.strip()


async def clamp_item(text: str, user_id: uuid_pkg.UUID, max_tokens: int | None = None) -> str:
    """An oversized single item (a long message, memory, or Notion page): keep its head and tail
    verbatim and replace the middle with a short summary (plan §4, N-52 — extended from extraction to
    chat, then to Notion classification via a larger `max_tokens`). Items within budget pass through
    untouched. `max_tokens` defaults to `CHAT_MAX_ITEM_TOKENS`, resolved at call time so the config
    stays patchable. The summary sub-call is billed as `call_type="conversation"` for every caller — a
    minor mis-label on the Notion path, not worth widening this shared helper (1.10.10 §8)."""
    budget = max_tokens if max_tokens is not None else settings.CHAT_MAX_ITEM_TOKENS
    if estimate_tokens(text) <= budget:
        return text
    keep = budget * 4 * 2 // 5  # chars kept verbatim at each of head and tail
    head, tail = text[:keep], text[-keep:]
    summary = await _complete_text(CLAMP_SYSTEM_PROMPT, text[keep:-keep], user_id)
    return f"{head}\n…[{summary}]…\n{tail}"


async def assemble_history(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation: dict[str, Any]
) -> AssembledHistory:
    """Token-budget history + summarize-the-middle. `conversation` is the ConversationRead dict
    (it carries the stored `summary` + `summary_through_seq` watermark). The newest turns are kept
    verbatim up to the budget; turns that have dropped out of that window since the last fold are
    summarized into the running summary and persisted, so the fold is incremental and bounded."""
    result = await crud_messages.get_multi(
        db=db,
        conversation_id=conversation["id"],
        user_id=user_id,
        type__in=["text", "task_confirmation"],
        sort_columns="seq",
        sort_orders="desc",
        limit=settings.CHAT_HISTORY_SCAN_LIMIT,
        schema_to_select=MessageRead,
        return_total_count=False,
    )
    turns = list(reversed(result["data"]))  # type: ignore[arg-type]  # chronological
    if not turns:
        return AssembledHistory(summary=conversation.get("summary"), tail=[])

    tail: list[dict[str, Any]] = []
    used = 0
    for turn in reversed(turns):  # newest first, keep at least the most recent turn
        cost = estimate_tokens(turn["content"])
        if tail and used + cost > settings.CHAT_HISTORY_TOKEN_BUDGET:
            break
        tail.append(turn)
        used += cost
    tail.reverse()
    tail_start_seq = tail[0]["seq"]

    watermark = conversation.get("summary_through_seq") or 0
    to_fold = [t for t in turns if watermark < t["seq"] < tail_start_seq]
    summary = conversation.get("summary")
    if to_fold:
        summary = await _fold(summary, to_fold, user_id)
        await crud_conversations.update(
            db=db,
            object={"summary": summary, "summary_through_seq": to_fold[-1]["seq"]},
            id=conversation["id"],
        )
    return AssembledHistory(summary=summary, tail=tail)


async def _fold(existing_summary: str | None, turns: list[dict[str, Any]], user_id: uuid_pkg.UUID) -> str:
    rendered = "\n".join(f"{t['role']}: {t['content']}" for t in turns)
    prior = f"Existing summary:\n{existing_summary}\n\n" if existing_summary else ""
    return await _complete_text(SUMMARY_SYSTEM_PROMPT, f"{prior}New older turns:\n{rendered}", user_id)


async def load_preferences(db: AsyncSession, user_id: uuid_pkg.UUID) -> list[str]:
    """The user's current learned preferences (N-60): the `detail` of each, de-duplicated newest-first,
    capped. Only active rows that hold one — scanning all recent rows would be mostly email."""
    stmt = (
        select(MemoryExtractionRecord.preferences)
        .where(
            MemoryExtractionRecord.user_id == user_id,
            MemoryExtractionRecord.superseded_at.is_(None),
            func.jsonb_array_length(MemoryExtractionRecord.preferences) > 0,
        )
        .order_by(MemoryExtractionRecord.created_at.desc())
        .limit(settings.CHAT_HISTORY_SCAN_LIMIT)
    )
    rows = (await db.execute(stmt)).scalars().all()
    seen: list[str] = []
    for prefs in rows:
        for pref in prefs or []:
            text = str(pref.get("detail") or "").strip()
            if text and text not in seen:
                seen.append(text)
                if len(seen) >= settings.CHAT_MAX_PREFERENCES:
                    return seen
    return seen


def format_preamble(user: dict[str, Any] | None, preferences: list[str]) -> str | None:
    """Bounded, stable context preloaded each turn: the user's name + learned preferences."""
    lines: list[str] = []
    name = (user.get("first_name") or "").strip() if user else ""
    if name:
        lines.append(f"The user's name is {name}.")
    if preferences:
        lines.append("Learned preferences:\n" + "\n".join(f"- {p}" for p in preferences))
    return "\n".join(lines) if lines else None
