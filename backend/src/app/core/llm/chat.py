"""The chat entry point (plan §5). A cheap per-turn intake router routes the turn three ways:
'simple' → the one-shot reply (today's path); 'agent' → the tool-using ReAct agent for a single
look-up/change; 'plan' → plan-and-execute (a high-tier step plan, then the agent works through it
with a larger budget). Channel-agnostic, same as the reply it wraps — `process_telegram_message`
calls this instead of `generate_conversation_reply` directly.

The agent runs the read + write tools (writes confirm-gated, slice 5) and verifies write claims
before replying (slice 6). While a briefing awaits a pick, intake still runs (Feature 1.17) with a
hint that a plain pick is 'simple' — the one-shot path owns the typed-pick detection.
"""

import uuid as uuid_pkg
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_agent_runs import crud_agent_runs
from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...crud.crud_tool_grants import crud_tool_grants
from ...crud.crud_users import crud_users
from ...schemas.agent_run import AgentRunCreateInternal, AgentRunRead, AgentRunStatus
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ...schemas.conversation import ConversationRead
from ...schemas.item_origin import ItemOrigin
from ...schemas.message import FeedOption, InterruptPayload, MessageChannel, MessageCreateInternal, MessageRead
from ...schemas.tool_grant import ToolGrantRead
from ..briefing.context import format_briefing_for_chat, load_todays_briefing
from ..briefing.schedule import today_line, user_zone
from ..config import settings
from ..goals.context import format_goals_for_chat, load_open_goals
from ..hours import hours_line
from ..notion.clarification import get_oldest_pending_clarification
from . import service
from .agent import DEFAULT_MAX_STEPS, AgentResult, AgentSuspended, StepCallback, run_agent
from .agent_notion_tools import CLARIFICATION_TOOLS
from .agent_tools import AGENT_TOOLS, current_turn_origin, mark_handled
from .context import assemble_history, format_preamble, load_preferences
from .conversation import ConversationReply, generate_conversation_reply
from .provider import LlmMessage, LlmProviderResponseFormat
from .retrieval import search_similar_memories
from .validation_retry import run_with_validation_retry

AGENT_CONFIRM_PREFIX = "agr:"
ASK_CALLBACK_PREFIX = "agi:"  # agent interrupt (ask_user) Telegram callbacks (Feature 1.11)

# The chat-agent's prompt + procedure version (plan §4 / D-11): bump when the agent system
# prompt, the intake/plan/verify procedure, or the tool catalogue changes meaningfully, so every
# agent run in `ai_decision_log` traces to the exact behaviour that produced it.
AGENT_PROMPT_VERSION = "chat-agent@5"

AGENT_SYSTEM_PROMPT = (
    "You are MyPA, a helpful personal assistant chatting with the user over a messaging channel. "
    "You can use tools to look up the user's tasks, goals, calendar, and remembered facts, and to make "
    "changes on their behalf. Use them when the answer depends on the user's data; otherwise just reply. "
    "Only tell the user an action is done when the tool result confirms it — if a tool reports an error, or "
    "that it could not find or could not tell apart the item you meant, say so or ask, never claim an action "
    "you did not get confirmation for. "
    "When choices conflict, prioritise in this order: the user's safety and their explicit permissions first, "
    "then the task they actually asked for, then the quality of the result, then speed and cost. "
    "When the user asks for a change (a task, goal, event or draft), call the tool straight away with what you "
    "have: the app shows it to them and asks them to confirm, so never ask in text first. "
    "Leave optional details out rather than asking for them. "
    "Before you suggest a specific time, or a change to the user's schedule or priorities, simulate it first — "
    "check for calendar conflicts with simulate_schedule and weigh it against their goals — and offer the "
    "lowest-risk option, noting the trade-off. "
    "To delete a task or goal use delete_items, and restore_item to bring one back. Never use complete_task "
    "or update_goal_status when asked to delete. "
    "When asked about their tasks or goals, answer with the list first, then offer help. "
    "You cannot send email or messages, set reminders, or contact anyone for the user: say so plainly and "
    "offer what you can do instead, such as saving a Gmail draft for them to send. "
    "Keep replies conversational and concise, and weigh the user's open goals when they ask what to focus on."
)

INTAKE_SYSTEM_PROMPT = (
    "Classify how to handle the user's latest message. "
    "'simple' — casual chat, greetings, or questions needing none of the user's data. "
    "'agent' — needs a single look-up or a single change to the user's tasks, goals, calendar, or memory "
    "(including deleting one or bringing it back, however briefly it is said), or to see or forget a briefing rule. "
    "'plan' — a multi-step request, or one whose steps depend on each other (do X then Y, reorganise several "
    "things, plan the day across tasks and the calendar). "
    "Read the latest message in the light of the recent conversation: an answer to something the assistant just "
    "asked, or a chase for something it said it would do ('yes', 'the second one', 'i am waiting'), is 'agent'. "
    "A greeting or thanks stays 'simple'. "
    "If unsure between agent and plan, choose 'plan'; if unsure whether any of the user's data is needed, "
    "choose 'agent'."
)

INTAKE_BRIEFING_HINT = (
    "Today's briefing is waiting for the user's choice; a message that only picks or answers it is 'simple'."
)

PLAN_SYSTEM_PROMPT = (
    "Break the user's request into a short ordered list of concrete steps you will carry out with your tools "
    "(look-ups and changes). One step per real action, no filler. If it is really just one step, return that one."
)

CLARIFICATION_SYSTEM_PROMPT = (
    "You are MyPA, helping the user clarify where a specific piece of their Notion content belongs. A block from "
    "their Notion was flagged as unclear. Use read_notion_clarification to see the actual block and the rest of "
    "its page before you ask or answer, and go back and forth with the user as needed. Resolve it by linking the "
    "block to one of their goals with link_notion_block_to_goal — or, if it's genuinely new, create the goal or "
    "task first and then link it. Keep it brief and concrete."
)

IntakeKind = Literal["simple", "agent", "plan"]


class IntakeRoute(BaseModel):
    model_config = ConfigDict(extra="forbid")
    route: IntakeKind


class AgentPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[str]


INTAKE_RESPONSE_FORMAT = LlmProviderResponseFormat(name="intake_route", schema_=IntakeRoute.model_json_schema())
PLAN_RESPONSE_FORMAT = LlmProviderResponseFormat(name="agent_plan", schema_=AgentPlan.model_json_schema())


INTAKE_WAITING_HINT = "The assistant is waiting for the user's approval or answer to its last question."
INTAKE_HISTORY_LIMIT = 6
INTAKE_HISTORY_CHARS = 300


async def classify_intake(
    latest_user_text: str,
    user_id: uuid_pkg.UUID,
    *,
    briefing_waiting: bool = False,
    history: list[LlmMessage] | None = None,
    waiting: bool = False,
) -> IntakeKind:
    """One cheap low-tier structured call. Unsure maps to 'agent'/'plan' (the model is told so, and
    a validation failure after retries would propagate — the same hard-fail contract as the rest of
    the structured paths)."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    draft = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="low",
        messages=[
            LlmMessage(role="system", content=INTAKE_SYSTEM_PROMPT),
            *([LlmMessage(role="system", content=INTAKE_BRIEFING_HINT)] if briefing_waiting else []),
            *([LlmMessage(role="system", content=INTAKE_WAITING_HINT)] if waiting else []),
            *(
                [LlmMessage(role="system", content="Recent conversation:\n" + "\n".join(
                    f"{m.role}: {(m.content or '')[:INTAKE_HISTORY_CHARS]}" for m in history[-INTAKE_HISTORY_LIMIT:]
                ))]
                if history
                else []
            ),
            LlmMessage(role="user", content=latest_user_text),
        ],
        response_format=INTAKE_RESPONSE_FORMAT,
        validate=IntakeRoute.model_validate_json,
        user_id=user_id,
        call_type="conversation",
    )
    return draft.route


async def plan_steps(context_messages: list[LlmMessage], user_id: uuid_pkg.UUID) -> list[str]:
    """Plan-and-execute (spec §3): one high-tier structured call that turns a multi-step request
    into an ordered step list, grounded in the same assembled context the agent will run with.
    Returns [] if the model plans nothing. Replanning is left to the ReAct loop, which re-reasons
    each step against the tool observations it gets back."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    draft = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="high",
        messages=[*context_messages, LlmMessage(role="system", content=PLAN_SYSTEM_PROMPT)],
        response_format=PLAN_RESPONSE_FORMAT,
        validate=AgentPlan.model_validate_json,
        user_id=user_id,
        call_type="agent",
    )
    return [step.strip() for step in draft.steps if step.strip()]


async def generate_chat_reply(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID, *, on_step: StepCallback | None = None
) -> ConversationReply:
    """The chat entry point. Returns the same `ConversationReply` shape as the one-shot reply, so
    the Telegram caller's typed-pick handling is unchanged; the agent branch never sets a pick. A
    `clarification` conversation (fold #6) always runs the agent with the Notion tools.

    `on_step` (the in-app SSE job passes it; Telegram leaves it None) fires per tool the agent runs,
    for the live action-trace indicator."""
    conversation = await crud_conversations.get(
        db=db, id=conversation_id, user_id=user_id, schema_to_select=ConversationRead
    )
    assert conversation is not None, "conversation vanished between the user turn and the reply"
    turn = await bind_turn_origin(db, user_id, conversation_id)
    channel: MessageChannel = turn["channel"] if turn else "in_app"

    if conversation["kind"] == "clarification":
        outcome = await _run_clarification_reply(db, user_id, conversation, on_step=on_step)
        return await _finish_agent_outcome(
            db, user_id, conversation_id, outcome, briefing=None, route="agent", channel=channel
        )

    user = await crud_users.get(db=db, id=user_id)
    briefing = await load_todays_briefing(db, user, datetime.now(UTC)) if user else None
    awaiting_pick = briefing is not None and briefing["resolved_at"] is None and bool(briefing["options"])

    latest = turn["content"] if turn else None
    # shortcut: a message that both picks and asks for something routes to the agent, so the pick isn't
    # recorded (the briefing card's buttons still work); split the turn if that proves common.
    route: IntakeKind = "simple"
    if turn and latest is not None:
        history, waiting = await _intake_history(db, user_id, conversation_id, turn["id"])
        route = await classify_intake(
            latest, user_id, briefing_waiting=awaiting_pick, history=history, waiting=waiting
        )
    if route == "simple":
        reply = await generate_conversation_reply(db, user_id, conversation_id)
        await record_agent_decision(db, user_id, conversation_id, AgentResult(text=reply.text, steps=0), route="simple")
        return reply

    assert latest is not None  # route is 'simple' whenever latest is None, so the agent path has text
    outcome = await _run_agent_reply(
        db, user_id, conversation_id, user, briefing, latest, plan=route == "plan", on_step=on_step
    )
    # The question is answerable, so extraction leaves the item to it.
    if isinstance(outcome, AgentSuspended) and outcome.kind == "confirm":
        await mark_handled(db, outcome.tool_name, outcome.arguments)
    return await _finish_agent_outcome(
        db, user_id, conversation_id, outcome, briefing=briefing, route=route, channel=channel
    )


async def _intake_history(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID, turn_id: uuid_pkg.UUID
) -> tuple[list[LlmMessage], bool]:
    """The few messages before this turn (oldest first), and whether the last of the assistant's is
    still an unanswered question."""
    result = await crud_messages.get_multi(
        db=db,
        conversation_id=conversation_id,
        user_id=user_id,
        type__in=["text", "task_confirmation", "interrupt"],
        sort_columns="seq",
        sort_orders="desc",
        limit=INTAKE_HISTORY_LIMIT + 1,
        schema_to_select=MessageRead,
        return_total_count=False,
    )
    rows: list[dict[str, Any]] = [r for r in result["data"] if r["id"] != turn_id]  # type: ignore[union-attr,index]
    rows = rows[:INTAKE_HISTORY_LIMIT]
    last = next((r for r in rows if r["role"] == "assistant"), None)
    waiting = bool(last and last["type"] != "text" and not last["resolved_at"])
    return [LlmMessage(role=r["role"], content=r["content"]) for r in reversed(rows)], waiting


async def _finish_agent_outcome(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    outcome: AgentResult | AgentSuspended,
    *,
    briefing: dict[str, Any] | None,
    route: IntakeKind,
    channel: MessageChannel,
) -> ConversationReply:
    """Shared tail for every agent run: a suspension persists the paused run and replies with the
    confirm keyboard (the resume job picks it up on the tap); a completed run is logged and its text
    returned."""
    if isinstance(outcome, AgentSuspended):
        status: AgentRunStatus = "awaiting_answer" if outcome.kind == "ask" else "awaiting_confirmation"
        origin = current_turn_origin.get()
        if origin and origin.message_id:  # the resume job binds back to this turn, not the newest one
            outcome.state["message_id"] = str(origin.message_id)
        run = await crud_agent_runs.create(
            db=db,
            object=AgentRunCreateInternal(
                user_id=user_id, conversation_id=conversation_id, status=status, state=outcome.state
            ),
            schema_to_select=AgentRunRead,
        )
        if outcome.kind == "ask":
            markup = await post_interrupt(db, user_id, conversation_id, run["id"], outcome)
            return ConversationReply(text=outcome.question, briefing=briefing, reply_markup=markup, interrupt=True)
        await post_confirmation(db, user_id, conversation_id, run["id"], outcome, channel)
        return ConversationReply(
            text=outcome.label,
            briefing=briefing,
            reply_markup=confirmation_keyboard(run["id"], outcome),
            interrupt=True,
        )
    await record_agent_decision(db, user_id, conversation_id, outcome, route=route)
    return ConversationReply(text=outcome.text, briefing=briefing)


def ask_keyboard(run_id: uuid_pkg.UUID, options: list[FeedOption], multiselect: bool) -> dict[str, Any]:
    """Telegram inline keyboard for an `ask_user` interrupt (Feature 1.11). Single: one button per
    option (`agi:<run>:<id>`). Multi: a toggle per option (`agi:<run>:tog:<id>`) plus a Done button
    (`agi:<run>:done`). ~46 bytes, under Telegram's 64-byte callback limit. Telegram-shaped until F1.3."""
    if multiselect:
        rows = [[{"text": o.label, "callback_data": f"{ASK_CALLBACK_PREFIX}{run_id}:tog:{o.id}"}] for o in options]
        rows.append([{"text": "✅ Done", "callback_data": f"{ASK_CALLBACK_PREFIX}{run_id}:done"}])
        return {"inline_keyboard": rows}
    return {
        "inline_keyboard": [
            [{"text": o.label, "callback_data": f"{ASK_CALLBACK_PREFIX}{run_id}:{o.id}"}] for o in options
        ]
    }


async def post_interrupt(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    run_id: uuid_pkg.UUID,
    outcome: AgentSuspended,
    channel: MessageChannel = "telegram",
) -> dict[str, Any]:
    """Store the typed `interrupt` message for an ask suspension (the in-app surface + the Telegram
    record) and return its Telegram ask keyboard. Code assigns option ids "1".."n" (FeedOption
    convention — never the AI). `channel` records the surface the question was delivered on — the
    resume path sets it from the answer's channel; the initial suspension of an in-app chat turn still
    records 'telegram' (shortcut: thread the channel through generate_chat_reply when it matters)."""
    options = [FeedOption(id=str(i), label=label) for i, label in enumerate(outcome.options, start=1)]
    await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=user_id,
            conversation_id=conversation_id,
            role="assistant",
            type="interrupt",
            channel=channel,
            content=outcome.question,
            options=options,
            payload=InterruptPayload(multiselect=outcome.multiselect),
            agent_run_id=run_id,
        ),
    )
    return ask_keyboard(run_id, options, outcome.multiselect)


async def post_confirmation(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    run_id: uuid_pkg.UUID,
    outcome: AgentSuspended,
    channel: MessageChannel,
) -> dict[str, Any]:
    """Store the `task_confirmation` message for a paused write (the one record for web and Telegram,
    1.19) and return it. Code assigns the option ids: y/n/a, or "1".."n" plus "0" for none."""
    if outcome.multiselect:
        options = [FeedOption(id=str(i), label=label) for i, label in enumerate(outcome.options, start=1)]
        options.append(FeedOption(id="0", label=outcome.keep_label))
    else:
        options = [FeedOption(id="y", label="Yes"), FeedOption(id="n", label="No")]
        if outcome.allow_always:
            options.append(FeedOption(id="a", label="Always"))
    message: dict[str, Any] = await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=user_id,
            conversation_id=conversation_id,
            role="assistant",
            type="task_confirmation",
            channel=channel,
            content=outcome.label,
            options=options,
            payload=InterruptPayload(multiselect=outcome.multiselect),
            agent_run_id=run_id,
        ),
        schema_to_select=MessageRead,
    )
    await record_approval(db, user_id, conversation_id, run_id, outcome.tool_name, "awaiting")
    return message


def confirmation_keyboard(run_id: uuid_pkg.UUID, outcome: AgentSuspended) -> dict[str, Any]:
    """The Telegram keyboard matching `post_confirmation`'s options."""
    if not outcome.multiselect:
        return confirm_keyboard(run_id, allow_always=outcome.allow_always)
    options = [FeedOption(id=str(i), label=label) for i, label in enumerate(outcome.options, start=1)]
    options.append(FeedOption(id="0", label=outcome.keep_label))
    return ask_keyboard(run_id, options, True)


async def record_approval(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    run_id: uuid_pkg.UUID,
    tool_name: str,
    approval: str,
    *,
    typed: bool = False,
) -> None:
    """Decision log: a write was asked about (awaiting) or answered (approved, refused, always,
    expired). Ids and outcomes only."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id,
            conversation_id=conversation_id,
            prompt_version=AGENT_PROMPT_VERSION,
            steps=0,
            verified=False,
            tools=[
                {"tool": tool_name, "run_id": str(run_id), "approval": approval}
                | ({"typed": True} if typed else {})
            ],
        ),
    )


async def record_agent_decision(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    result: AgentResult,
    *,
    route: IntakeKind | None = None,
) -> None:
    """One metadata-only `ai_decision_log` row per completed agent run (plan §6): the tools it
    called + their outcomes, the step count, the verify flag, and the prompt version — no user
    content. Written here for a run that finished inline, and by the resume job for a run that
    was confirmed. (1.14 adds the token ledger; this is the basic decision trace. The refuse-at-cap
    seam belongs to 1.11/1.14's LLM budget, not here.)

    `route` (1.17) is the intake route; the simple path logs a row too (steps=0, no tools). A run
    resumed after a confirm/ask tap logs route=None — the suspended state doesn't carry it."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id,
            conversation_id=conversation_id,
            prompt_version=AGENT_PROMPT_VERSION,
            steps=result.steps,
            verified=result.verified,
            tools=[{"tool": name, "ok": ok} for name, ok in result.tool_outcomes],
            route=route,
        ),
    )


async def load_tool_grants(db: AsyncSession, user_id: uuid_pkg.UUID) -> frozenset[str]:
    """The tool names the user has permanently granted ("♾ Always") — those write tools run
    inline instead of suspending the run."""
    result = await crud_tool_grants.get_multi(
        db=db, user_id=user_id, schema_to_select=ToolGrantRead, return_total_count=False, limit=100
    )
    return frozenset(row["tool_name"] for row in result["data"])  # type: ignore[union-attr]


def confirm_keyboard(run_id: uuid_pkg.UUID, *, allow_always: bool = True) -> dict[str, Any]:
    """Telegram inline keyboard for a pending write confirmation: `agr:<run id>:<y|n|a>`
    (~42 bytes, under Telegram's 64-byte callback limit). Telegram-shaped until F1.2."""
    row = [
        ("✅ Yes", f"{AGENT_CONFIRM_PREFIX}{run_id}:y"),
        ("❌ No", f"{AGENT_CONFIRM_PREFIX}{run_id}:n"),
        ("♾ Always", f"{AGENT_CONFIRM_PREFIX}{run_id}:a"),
    ][: 3 if allow_always else 2]
    return {"inline_keyboard": [[{"text": text, "callback_data": data} for text, data in row]]}


async def today_message(db: AsyncSession, user_id: uuid_pkg.UUID) -> str | None:
    user = await crud_users.get(db=db, id=user_id)
    return agent_date_line(user, datetime.now(UTC)) if user else None


def agent_date_line(user: Mapping[str, Any], now: datetime) -> str:
    """Today, the coming weekdays spelled out (the small model miscounts "Friday") and the user's hours."""
    today = now.astimezone(user_zone(user["timezone"]))
    days = ", ".join(f"{day:%A} {day.date().isoformat()}" for day in (today + timedelta(days=n) for n in range(1, 8)))
    return f"{today_line(user, now)} The coming days: {days}. {hours_line(user)}"


async def bind_turn_origin(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID, message_id: str | None = None
) -> dict[str, Any] | None:
    """Load the conversation's latest user turn and set it as the origin of anything the agent creates
    in this run (1.17) — called before every agent run, inline or resumed. Returns the turn.
    `message_id` is the turn a resumed run started from."""
    conversation = await crud_conversations.get(
        db=db, id=conversation_id, user_id=user_id, schema_to_select=ConversationRead
    )
    turn = None
    if message_id:
        turn = await crud_messages.get(
            db=db, id=uuid_pkg.UUID(message_id), user_id=user_id, schema_to_select=MessageRead
        )
    turn = turn or await _latest_user_turn(db, user_id, conversation_id)
    current_turn_origin.set(
        ItemOrigin(
            kind="chat_agent",
            ref=str(conversation_id),
            label=conversation["title"] if conversation else None,
            occurred_at=turn["created_at"],
            url=f"/chat?c={conversation_id}",
            excerpt=turn["content"],
            message_id=turn["id"],
        )
        if turn
        else None
    )
    return turn


async def _latest_user_turn(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID
) -> dict[str, Any] | None:
    result = await crud_messages.get_multi(
        db=db,
        conversation_id=conversation_id,
        user_id=user_id,
        role="user",
        type="text",
        sort_columns="seq",
        sort_orders="desc",
        limit=1,
        schema_to_select=MessageRead,
        return_total_count=False,
    )
    rows = result["data"]
    return rows[0] if rows else None  # type: ignore[index,return-value]


async def _run_clarification_reply(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation: dict[str, Any], *, on_step: StepCallback | None = None
) -> AgentResult | AgentSuspended:
    """A turn in a Notion clarification conversation (fold #6): the agent runs with the Notion
    clarification tools on top of the normal set, seeded with which block it's resolving and the
    user's open goals, and works the back-and-forth until the block is linked."""
    history = await assemble_history(db, user_id, conversation)
    messages = [LlmMessage(role="system", content=CLARIFICATION_SYSTEM_PROMPT)]
    if today := await today_message(db, user_id):
        messages.append(LlmMessage(role="system", content=today))
    pending = await get_oldest_pending_clarification(db, user_id)
    if pending:
        messages.append(
            LlmMessage(
                role="system",
                content=(
                    f"The Notion block being clarified is on page {pending['notion_page_id']}. "
                    "Call read_notion_clarification to read it before deciding."
                ),
            )
        )
    open_goals = await load_open_goals(db, user_id)
    if open_goals:
        messages.append(
            LlmMessage(role="system", content=f"The user's open goals:\n{format_goals_for_chat(open_goals)}")
        )
    messages += [LlmMessage(role=t["role"], content=t["content"]) for t in history.tail]

    grants = await load_tool_grants(db, user_id)
    return await run_agent(
        db, user_id, messages, AGENT_TOOLS + CLARIFICATION_TOOLS, tier="medium", grants=grants, on_step=on_step
    )


async def _run_agent_reply(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    user: dict[str, Any] | None,
    briefing: dict[str, Any] | None,
    latest: str,
    plan: bool = False,
    on_step: StepCallback | None = None,
) -> AgentResult | AgentSuspended:
    """Build the agent's initial messages from the context pipeline (slice 3) plus the reused
    memory/goals/briefing context, then run the ReAct loop with the read + write tools. Returns
    the raw agent outcome: a plain answer, or a suspension awaiting the user's write confirmation.

    `plan=True` (a multi-step route) first makes one high-tier planning call and hands the agent
    its step list, with a larger step budget to work through it (plan-and-execute, spec §3)."""
    conversation = await crud_conversations.get(
        db=db, id=conversation_id, user_id=user_id, schema_to_select=ConversationRead
    )
    assert conversation is not None, "conversation vanished between the user turn and the reply"
    history = await assemble_history(db, user_id, conversation)

    messages = [LlmMessage(role="system", content=AGENT_SYSTEM_PROMPT)]
    if user:
        messages.append(LlmMessage(role="system", content=agent_date_line(user, datetime.now(UTC))))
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

    max_steps = DEFAULT_MAX_STEPS
    if plan:
        steps = await plan_steps(messages, user_id)
        if len(steps) > 1:  # a single "step" isn't a plan — just run it
            plan_text = "\n".join(f"{i}. {step}" for i, step in enumerate(steps, start=1))
            messages.append(
                LlmMessage(
                    role="system",
                    content=(
                        f"Your plan for this request:\n{plan_text}\n"
                        "Work through it in order with your tools, and adjust if a step's result changes things."
                    ),
                )
            )
            max_steps = settings.CHAT_PLAN_MAX_STEPS

    grants = await load_tool_grants(db, user_id)
    return await run_agent(
        db, user_id, messages, AGENT_TOOLS, tier="medium", grants=grants, max_steps=max_steps, on_step=on_step
    )
