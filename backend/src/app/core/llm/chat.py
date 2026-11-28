"""The chat entry point (plan §5). A cheap per-turn intake router picks the one-shot reply
(today's path, now the 'simple' branch) for simple turns and the tool-using agent for
complex / tool-worthy / unsure turns. Channel-agnostic, same as the reply it wraps —
`process_telegram_message` calls this instead of `generate_conversation_reply` directly.

Read-only this slice (the agent runs the §7 read tools); write tools + the confirm guardrail
arrive in slice 5. A briefing awaiting a pick always takes the one-shot path, which owns the
typed-pick detection.
"""

import uuid as uuid_pkg
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...crud.crud_users import crud_users
from ...schemas.conversation import ConversationRead
from ...schemas.message import MessageRead
from ..briefing.context import format_briefing_for_chat, load_todays_briefing
from ..goals.context import format_goals_for_chat, load_open_goals
from . import service
from .agent import run_agent
from .agent_tools import READ_TOOLS
from .context import assemble_history, format_preamble, load_preferences
from .conversation import ConversationReply, generate_conversation_reply
from .provider import LlmMessage, LlmProviderResponseFormat
from .retrieval import search_similar_memories
from .validation_retry import run_with_validation_retry

AGENT_SYSTEM_PROMPT = (
    "You are MyPA, a helpful personal assistant chatting with the user over a messaging channel. "
    "You can use tools to look up the user's tasks, goals, calendar, and remembered facts before you "
    "answer. Use them when the answer depends on the user's data; otherwise just reply. Keep replies "
    "conversational and concise, and weigh the user's open goals when they ask what to focus on."
)

INTAKE_SYSTEM_PROMPT = (
    "Classify how to handle the user's latest message. Choose 'agent' if answering needs to look up or "
    "change the user's tasks, goals, calendar, or memory, or needs multiple steps. Choose 'simple' for "
    "casual chat, greetings, or general questions that need none of the user's data. If unsure, choose 'agent'."
)


class IntakeRoute(BaseModel):
    model_config = ConfigDict(extra="forbid")
    route: Literal["simple", "agent"]


INTAKE_RESPONSE_FORMAT = LlmProviderResponseFormat(name="intake_route", schema_=IntakeRoute.model_json_schema())


async def classify_intake(latest_user_text: str) -> Literal["simple", "agent"]:
    """One cheap low-tier structured call. Unsure maps to 'agent' (the model is told so, and a
    validation failure after retries would propagate — the same hard-fail contract as the rest of
    the structured paths)."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    draft = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="low",
        messages=[
            LlmMessage(role="system", content=INTAKE_SYSTEM_PROMPT),
            LlmMessage(role="user", content=latest_user_text),
        ],
        response_format=INTAKE_RESPONSE_FORMAT,
        validate=IntakeRoute.model_validate_json,
    )
    return draft.route


async def generate_chat_reply(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID
) -> ConversationReply:
    """The chat entry point. Returns the same `ConversationReply` shape as the one-shot reply, so
    the Telegram caller's typed-pick handling is unchanged; the agent branch never sets a pick."""
    user = await crud_users.get(db=db, id=user_id)
    briefing = await load_todays_briefing(db, user, datetime.now(UTC)) if user else None
    awaiting_pick = briefing is not None and briefing["resolved_at"] is None and bool(briefing["options"])

    latest = await _latest_user_text(db, user_id, conversation_id)
    if awaiting_pick or latest is None or await classify_intake(latest) == "simple":
        return await generate_conversation_reply(db, user_id, conversation_id)

    text = await _run_agent_reply(db, user_id, conversation_id, user, briefing, latest)
    return ConversationReply(text=text, briefing=briefing)


async def _latest_user_text(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID
) -> str | None:
    result = await crud_messages.get_multi(
        db=db,
        conversation_id=conversation_id,
        user_id=user_id,
        type="text",
        sort_columns="seq",
        sort_orders="desc",
        limit=1,
        schema_to_select=MessageRead,
        return_total_count=False,
    )
    rows = result["data"]
    return rows[0]["content"] if rows else None  # type: ignore[index]


async def _run_agent_reply(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    user: dict[str, Any] | None,
    briefing: dict[str, Any] | None,
    latest: str,
) -> str:
    """Build the agent's initial messages from the context pipeline (slice 3) plus the reused
    memory/goals/briefing context, then run the ReAct loop with the read tools."""
    conversation = await crud_conversations.get(
        db=db, id=conversation_id, user_id=user_id, schema_to_select=ConversationRead
    )
    assert conversation is not None, "conversation vanished between the user turn and the reply"
    history = await assemble_history(db, user_id, conversation)

    messages = [LlmMessage(role="system", content=AGENT_SYSTEM_PROMPT)]
    preamble = format_preamble(user, await load_preferences(db, user_id))
    if preamble:
        messages.append(LlmMessage(role="system", content=preamble))
    if history.summary:
        messages.append(LlmMessage(role="system", content=f"Summary of earlier conversation:\n{history.summary}"))
    relevant = await search_similar_memories(db, user_id, latest)
    if relevant:
        block = "\n".join(f"- {r.summary}" for r in relevant)
        messages.append(LlmMessage(role="system", content=f"Relevant remembered context:\n{block}"))
    open_goals = await load_open_goals(db, user_id)
    if open_goals:
        messages.append(
            LlmMessage(role="system", content=f"The user's open goals:\n{format_goals_for_chat(open_goals)}")
        )
    if user and briefing:
        messages.append(LlmMessage(role="system", content=format_briefing_for_chat(briefing, user)))
    messages += [LlmMessage(role=t["role"], content=t["content"]) for t in history.tail]

    result = await run_agent(db, user_id, messages, READ_TOOLS, tier="medium")
    return result.text
