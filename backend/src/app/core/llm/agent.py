"""The channel-agnostic chat-agent harness: a ReAct loop over the tool-calling provider
layer (slice 1). `think -> tool_call -> run tool -> observe -> ...` until the model stops
calling tools or the step budget runs out.

The initial prompt + context (system prompt, remembered context, history) is built by the
caller — the context pipeline (slice 3) and the chat wiring (slice 4) — not here, same
reuse principle as `generate_conversation_reply`. Read tools run inline. A write tool the
user hasn't permanently granted **suspends** the run (plan §3.1): the loop returns
`AgentSuspended` carrying everything needed to resume it after the user confirms on Telegram
(persisted as an `agent_run` row by the caller). `resume_agent` picks it back up.
"""

import uuid as uuid_pkg
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ..logger import logging
from . import service
from .provider import LlmMessage, LlmTier, ToolCall, ToolDefinition

logger = logging.getLogger(__name__)

ToolHandler = Callable[[AsyncSession, uuid_pkg.UUID, dict], Awaitable[str]]

DEFAULT_MAX_STEPS = 6


@dataclass(frozen=True)
class Tool:
    definition: ToolDefinition
    handler: ToolHandler
    writes: bool = False  # a write tool suspends the run for confirmation unless permanently granted
    # Builds the human confirm prompt from the call's arguments ("Create task 'X'?"); a generic
    # label is used when absent. Only meaningful for write tools.
    confirm_label: Callable[[dict], str] | None = None


@dataclass
class AgentResult:
    text: str
    steps: int
    # (name, arguments) of every tool call made, in order — for tests now, the decision log later.
    tool_calls: list[tuple[str, dict]] = field(default_factory=list)


@dataclass
class AgentSuspended:
    """A write tool call needs the user's confirmation; the loop is paused. `state` is the
    serialized run (transcript + the still-pending calls, the write awaiting confirmation
    first) that `resume_agent` reads back after the user decides."""

    tool_name: str
    arguments: dict
    label: str
    state: dict[str, Any]
    tool_calls: list[tuple[str, dict]] = field(default_factory=list)


async def run_agent(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    messages: list[LlmMessage],
    tools: list[Tool],
    tier: LlmTier = "medium",
    max_steps: int = DEFAULT_MAX_STEPS,
    grants: frozenset[str] = frozenset(),
) -> AgentResult | AgentSuspended:
    """Drives the model with `tools` until it answers in plain text (`AgentResult`) or hits a
    write it may not run unattended (`AgentSuspended`). Each tool call runs its handler (scoped
    to `user_id`) and its result is fed back as a `tool` message; a handler error is fed back
    too, so the model can recover or explain rather than crashing the turn (plan §5)."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    return await _drive(
        db, user_id, list(messages), tools, grants, tier, step=1, pending=[], made=[], max_steps=max_steps
    )


async def resume_agent(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    state: dict[str, Any],
    decision: str,
    tools: list[Tool],
    grants: frozenset[str] = frozenset(),
) -> AgentResult | AgentSuspended:
    """Continue a suspended run after the user's confirm decision. `decision` is 'run' (the
    user said Yes/Always — execute the pending write) or 'skip' (No — feed a declined
    observation instead). A fresh grant for the tool is the caller's job (it adds the name to
    `grants` here), so a later call to the same tool in this same run no longer suspends."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    work = [LlmMessage.model_validate(m) for m in state["messages"]]
    pending = [ToolCall.model_validate(c) for c in state["remaining_calls"]]
    made: list[tuple[str, dict]] = [(name, args) for name, args in state["made"]]
    registry = {t.definition.name: t for t in tools}

    call = pending.pop(0)  # the write awaiting confirmation
    made.append((call.name, call.arguments))
    if decision == "run":
        observation = await _run_tool(db, user_id, registry, call.name, call.arguments)
    else:
        observation = f"The user declined to run '{call.name}', so it was not performed."
    work.append(LlmMessage(role="tool", tool_call_id=call.id, content=observation))

    return await _drive(
        db, user_id, work, tools, grants, state["tier"], step=state["step"], pending=pending, made=made,
        max_steps=state["max_steps"],
    )


async def _drive(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    work: list[LlmMessage],
    tools: list[Tool],
    grants: frozenset[str],
    tier: LlmTier,
    step: int,
    pending: list[ToolCall],
    made: list[tuple[str, dict]],
    max_steps: int,
) -> AgentResult | AgentSuspended:
    assert service.llm_service is not None
    registry = {t.definition.name: t for t in tools}
    tool_defs = [t.definition for t in tools]

    while True:
        # Drain the current assistant turn's tool calls; a write without a grant suspends.
        while pending:
            call = pending[0]
            tool = registry.get(call.name)
            if tool is not None and tool.writes and call.name not in grants:
                label = tool.confirm_label(call.arguments) if tool.confirm_label else f"Run {call.name}?"
                state = {
                    "messages": [m.model_dump(mode="json") for m in work],
                    "remaining_calls": [c.model_dump(mode="json") for c in pending],
                    "step": step,
                    "tier": tier,
                    "made": [[name, args] for name, args in made],
                    "max_steps": max_steps,
                }
                return AgentSuspended(call.name, call.arguments, label, state, made)
            pending.pop(0)
            made.append((call.name, call.arguments))
            observation = await _run_tool(db, user_id, registry, call.name, call.arguments)
            work.append(LlmMessage(role="tool", tool_call_id=call.id, content=observation))

        if step > max_steps:
            break
        result = await service.llm_service.complete(tier=tier, messages=work, tools=tool_defs, tool_choice="auto")
        step += 1
        if result.stop_reason != "tool_use" or not result.tool_calls:
            return AgentResult(text=result.text, steps=step, tool_calls=made)
        work.append(LlmMessage(role="assistant", content=result.text or None, tool_calls=result.tool_calls))
        pending = list(result.tool_calls)

    # Budget exhausted mid-tool-use: one final no-tools call so the user gets a reply, not nothing.
    final = await service.llm_service.complete(tier=tier, messages=work)
    return AgentResult(text=final.text, steps=max_steps, tool_calls=made)


async def _run_tool(
    db: AsyncSession, user_id: uuid_pkg.UUID, registry: dict[str, Tool], name: str, arguments: dict
) -> str:
    tool = registry.get(name)
    if tool is None:
        return f"Error: unknown tool '{name}'."
    try:
        return await tool.handler(db, user_id, arguments)
    except Exception as exc:
        logger.exception(f"Agent tool '{name}' failed for user {user_id}")
        return f"Error running '{name}': {exc}"
