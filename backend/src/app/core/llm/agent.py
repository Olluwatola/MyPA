"""The channel-agnostic chat-agent harness: a ReAct loop over the tool-calling provider
layer (slice 1). `think -> tool_call -> run tool -> observe -> ...` until the model stops
calling tools or the step budget runs out.

The initial prompt + context (system prompt, remembered context, history) is built by the
caller — the context pipeline (slice 3) and the chat wiring (slice 4) — not here, same
reuse principle as `generate_conversation_reply`. All read tools run inline; write tools
and the confirm/suspend guardrail arrive in slice 5.
"""

import uuid as uuid_pkg
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from ..logger import logging
from . import service
from .provider import LlmMessage, LlmTier, ToolDefinition

logger = logging.getLogger(__name__)

ToolHandler = Callable[[AsyncSession, uuid_pkg.UUID, dict], Awaitable[str]]

DEFAULT_MAX_STEPS = 6


@dataclass(frozen=True)
class Tool:
    definition: ToolDefinition
    handler: ToolHandler
    writes: bool = False  # marks a tool as needing confirmation (acted on from slice 5)


@dataclass
class AgentResult:
    text: str
    steps: int
    # (name, arguments) of every tool call made, in order — for tests now, the decision log later.
    tool_calls: list[tuple[str, dict]] = field(default_factory=list)


async def run_agent(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    messages: list[LlmMessage],
    tools: list[Tool],
    tier: LlmTier = "medium",
    max_steps: int = DEFAULT_MAX_STEPS,
) -> AgentResult:
    """Drives the model with `tools` until it answers in plain text. Each tool call runs
    its handler (scoped to `user_id`) and its result is fed back as a `tool` message; a
    handler error is fed back too, so the model can recover or explain rather than crashing
    the turn (plan §5)."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    registry = {t.definition.name: t for t in tools}
    tool_defs = [t.definition for t in tools]
    work = list(messages)
    made: list[tuple[str, dict]] = []

    for step in range(1, max_steps + 1):
        result = await service.llm_service.complete(tier=tier, messages=work, tools=tool_defs, tool_choice="auto")
        if result.stop_reason != "tool_use" or not result.tool_calls:
            return AgentResult(text=result.text, steps=step, tool_calls=made)

        work.append(LlmMessage(role="assistant", content=result.text or None, tool_calls=result.tool_calls))
        for call in result.tool_calls:
            made.append((call.name, call.arguments))
            observation = await _run_tool(db, user_id, registry, call.name, call.arguments)
            work.append(LlmMessage(role="tool", tool_call_id=call.id, content=observation))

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
