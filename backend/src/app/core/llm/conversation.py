"""Channel-agnostic ad-hoc-chat reply pipeline — sibling to extraction.py/
onboarding_synthesis.py/retrieval.py, deliberately not Telegram-specific so a future
in-app chat endpoint can reuse `generate_conversation_reply` (plus
`core/briefing/picks.py::apply_typed_pick`) unchanged.

Feature 1.10: the reply step sees today's morning briefing (read from the feed, not from chat
history — see core/briefing/context.py). While it's still unanswered, the same single call also
says whether the user's message picks one of its directions or states their own plan — no
extra LLM call (decided 2026-10-07). Otherwise the call is a plain-text completion as before.
"""

import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_messages import crud_messages
from ...crud.crud_users import crud_users
from ...schemas.message import BriefingPickDraft, ConversationReplyDraft, MessageRead
from ..briefing.context import format_briefing_for_chat, load_todays_briefing
from ..briefing.schedule import today_line
from ..goals.context import format_goals_for_chat, load_open_goals
from . import service
from .provider import LlmMessage, LlmProviderResponseFormat
from .retrieval import search_similar_memories
from .validation_retry import run_with_validation_retry

CONVERSATION_HISTORY_LIMIT = 10

SYSTEM_PROMPT = (
    "You are MyPA, a helpful personal assistant chatting with the user over a messaging "
    "channel. Reply conversationally and concisely, grounding your answer in the "
    "conversation history and any remembered context provided below. When the user asks what "
    "to focus on, weigh their open goals. If a morning briefing is shown below, you can refer to it. "
    "In this reply you can't look anything up or take any action; never say you are searching, scanning or "
    "doing something — answer from what's shown, or say plainly you can't from here."
)

BRIEFING_PICK_INSTRUCTIONS = (
    "Today's briefing is still waiting for the user's choice. If the user's latest message picks one of "
    "its directions (by number, by label, or clearly by meaning), set briefing_pick to "
    '{"kind": "option", "option_id": <that direction\'s id>}. If it clearly states their own plan for the '
    'day instead, set {"kind": "own_plan"}. Otherwise leave briefing_pick empty. If they did pick, make '
    "your reply one short, focused next step for that choice (one or two sentences), using exact calendar "
    "times where useful."
)

CONVERSATION_REPLY_RESPONSE_FORMAT = LlmProviderResponseFormat(
    name="reply_to_user", schema_=ConversationReplyDraft.model_json_schema()
)


@dataclass(frozen=True)
class ConversationReply:
    text: str
    # Today's briefing as the reply step saw it (None if there's none today).
    briefing: dict[str, Any] | None = None
    # Set only when the briefing was unanswered and the message answered it.
    briefing_pick: BriefingPickDraft | None = None
    # A Telegram inline keyboard to attach to this reply — set by the agent's confirm guardrail
    # when a write needs the user's OK (1.10.7 slice 5). Telegram-shaped until the in-app
    # confirm UI arrives with F1.2; a one-shot reply never sets it.
    reply_markup: dict[str, Any] | None = None
    # True when the reply is an `ask_user` interrupt (Feature 1.11): the typed `interrupt` message
    # is already stored, so the Telegram caller must not also store a plain text copy.
    interrupt: bool = False


async def generate_conversation_reply(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID
) -> ConversationReply:
    """Reads THIS conversation's persisted last-N text turns (already includes the just-stored
    current user turn as the most recent row — the caller stores that row BEFORE calling this),
    ordered by `seq`, and generates the next reply. Continuity with other conversations is the
    memory system's job (search_similar_memories below), not shared raw history. Never risks the
    current turn appearing twice in the prompt, since this function only ever reads what's already
    persisted."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."

    result = await crud_messages.get_multi(
        db=db,
        conversation_id=conversation_id,
        user_id=user_id,
        # What was said, plus the confirmations asked; briefings/interrupts are injected separately.
        type__in=["text", "task_confirmation"],
        sort_columns="seq",
        sort_orders="desc",
        limit=CONVERSATION_HISTORY_LIMIT,
        schema_to_select=MessageRead,
        return_total_count=False,
    )
    recent = list(reversed(result["data"]))  # type: ignore[arg-type]

    relevant = await search_similar_memories(db, user_id, recent[-1]["content"])

    messages = [LlmMessage(role="system", content=SYSTEM_PROMPT)]
    if user := await crud_users.get(db=db, id=user_id):
        messages.append(LlmMessage(role="system", content=today_line(user, datetime.now(UTC))))
    if relevant:
        memory_block = "\n".join(f"- {record.summary}" for record in relevant)
        messages.append(LlmMessage(role="system", content=f"Relevant remembered context:\n{memory_block}"))

    # Open goals only (PRD §5.9) — paused/dropped/done/deleted are left out by the loader.
    open_goals = await load_open_goals(db, user_id)
    if open_goals:
        messages.append(
            LlmMessage(
                role="system",
                content=(
                    "The user's open goals (use them when helping them prioritise):\n"
                    f"{format_goals_for_chat(open_goals)}"
                ),
            )
        )

    user = await crud_users.get(db=db, id=user_id)
    briefing = await load_todays_briefing(db, user, datetime.now(UTC)) if user else None
    if user and briefing:
        messages.append(LlmMessage(role="system", content=format_briefing_for_chat(briefing, user)))
    awaiting_pick = briefing is not None and briefing["resolved_at"] is None and bool(briefing["options"])
    if awaiting_pick:
        messages.append(LlmMessage(role="system", content=BRIEFING_PICK_INSTRUCTIONS))

    messages += [LlmMessage(role=row["role"], content=row["content"]) for row in recent]

    if not awaiting_pick:
        result_completion = await service.llm_service.complete(
            tier="medium", messages=messages, user_id=user_id, call_type="conversation"
        )
        return ConversationReply(text=result_completion.text, briefing=briefing)

    draft = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="medium",
        messages=messages,
        response_format=CONVERSATION_REPLY_RESPONSE_FORMAT,
        validate=ConversationReplyDraft.model_validate_json,
        user_id=user_id,
        call_type="conversation",
    )
    pick = draft.briefing_pick
    # Only an option the user was actually shown counts (same rule as 1.9's goal ids).
    shown = {option["id"] for option in briefing["options"]}  # type: ignore[index]
    if pick is not None and pick.kind == "option" and pick.option_id not in shown:
        pick = None
    return ConversationReply(text=draft.reply, briefing=briefing, briefing_pick=pick)
