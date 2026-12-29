"""The channel-agnostic chat-agent harness: a ReAct loop over the tool-calling provider
layer (slice 1). `think -> tool_call -> run tool -> observe -> ...` until the model stops
calling tools or the step budget runs out.

The initial prompt + context (system prompt, remembered context, history) is built by the
caller — the context pipeline (slice 3) and the chat wiring (slice 4) — not here, same
reuse principle as `generate_conversation_reply`. Read tools run inline. A write tool the
user hasn't permanently granted **suspends** the run (plan §3.1): the loop returns
`AgentSuspended` carrying everything needed to resume it after the user confirms on Telegram
(persisted as an `agent_run` row by the caller). `resume_agent` picks it back up.

Verification (slice 6, spec §5): a write handler raises `ToolActionFailed` when the action
could not be performed (bad input, no/ambiguous match) — it didn't happen. The loop records
those, and before the final reply runs one light self-reflection pass that forces the reply
to not claim a write that failed. No per-call LLM-judge (spec §5).
"""

import uuid as uuid_pkg
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from ..briefing.schedule import TODAY_PREFIX
from ..logger import logging
from ..privacy.audit import record_pass, record_reinsertion
from ..privacy.redact import Redactor
from . import service
from .provider import LlmCompletionResult, LlmMessage, LlmTier, ToolCall, ToolDefinition
from .transcript import run_transcript

logger = logging.getLogger(__name__)

ToolHandler = Callable[[AsyncSession, uuid_pkg.UUID, dict], Awaitable[str]]

# Fired once per tool the loop is about to run, with the tool NAME only (never its arguments) — the
# action-trace "train of thought" shown in-app. Provider-agnostic: it lives in the loop, above the
# provider layer, so it covers every provider identically. Best-effort; raising is the caller's risk.
StepCallback = Callable[[str], Awaitable[None]]

DEFAULT_MAX_STEPS = 6

# Option caps for the ask_user interrupt (Feature 1.11), enforced here where the suspension is
# built. shortcut: the only interrupts tool is ask_user, so its caps live in the harness; move
# onto Tool if a second interrupts tool ever appears.
ASK_MAX_OPTIONS = {False: 3, True: 9}  # single-answer, multi-select


class ToolActionFailed(Exception):
    """A write handler raises this when the action could not be performed as asked (missing
    input, no match, ambiguous match). Its message is still fed to the model as the
    observation, but the harness also records that this write did NOT happen, so the final
    reply is verified against it (slice 6)."""


@dataclass(frozen=True)
class Prepared:
    """The items a write is about to touch, matched before the user is asked (delete/restore)."""

    label: str
    ids: list[str]
    titles: list[str]
    keep_label: str  # the "none of them" button when there are several
    # Values fixed at match time, saved with the paused call over whatever the model sent, so what
    # runs is what was shown.
    arguments: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Tool:
    definition: ToolDefinition
    handler: ToolHandler
    writes: bool = False  # a write tool suspends the run for confirmation unless permanently granted
    # An interrupt tool (ask_user) always suspends to get input from the user; the answer, not a
    # handler result, becomes its observation. Its handler is never run (Feature 1.11).
    interrupts: bool = False
    # Builds the human confirm prompt from the call's arguments ("Create task 'X'?"); a generic
    # label is used when absent. Only meaningful for write tools.
    confirm_label: Callable[[dict], str] | None = None
    # Matches the items first, so the user approves named ones; the matched ids are saved with the
    # paused call. Such a write always asks: a stored "Always" grant is ignored.
    prepare: Callable[[AsyncSession, uuid_pkg.UUID, dict], Awaitable[Prepared]] | None = None
    # Whether the user may answer "Always" (1.20). Off unless a tool opts in: anything that reaches
    # outside the app's own tasks and goals asks every time.
    always_allowed: bool = False
    # Its result carries outside text (email, calendar, contacts), masked before the model sees it.
    outside: bool = False


@dataclass
class AgentResult:
    text: str
    steps: int
    # (name, arguments) of every tool call made, in order — for tests.
    tool_calls: list[tuple[str, dict]] = field(default_factory=list)
    # (name, ok) of every tool call, in order — the metadata the decision log stores (no args).
    tool_outcomes: list[tuple[str, bool]] = field(default_factory=list)
    # True when the reply went through the verify-before-claim reflection pass (a write failed).
    verified: bool = False


@dataclass
class AgentSuspended:
    """The loop is paused waiting on the user. `kind="confirm"` — a write tool needs a yes/no;
    `kind="ask"` — an `ask_user` interrupt needs the user's answer (`question`/`options`/
    `multiselect` describe it; Feature 1.11). `state` is the serialized run (transcript + the
    still-pending calls, the paused one first) that `resume_agent` reads back after the user acts."""

    tool_name: str
    arguments: dict
    label: str
    state: dict[str, Any]
    kind: Literal["confirm", "ask"] = "confirm"
    question: str = ""
    options: list[str] = field(default_factory=list)
    multiselect: bool = False
    tool_calls: list[tuple[str, dict]] = field(default_factory=list)
    allow_always: bool = True
    keep_label: str = ""


async def run_agent(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    messages: list[LlmMessage],
    tools: list[Tool],
    tier: LlmTier = "medium",
    max_steps: int = DEFAULT_MAX_STEPS,
    grants: frozenset[str] = frozenset(),
    on_step: StepCallback | None = None,
) -> AgentResult | AgentSuspended:
    """Drives the model with `tools` until it answers in plain text (`AgentResult`) or hits a
    write it may not run unattended (`AgentSuspended`). Each tool call runs its handler (scoped
    to `user_id`) and its result is fed back as a `tool` message; a handler error is fed back
    too, so the model can recover or explain rather than crashing the turn (plan §5)."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    return await _drive(
        db, user_id, list(messages), tools, grants, tier, step=1, pending=[], made=[], outcomes=[], failures=[],
        max_steps=max_steps, on_step=on_step,
    )


async def resume_agent(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    state: dict[str, Any],
    tools: list[Tool],
    grants: frozenset[str] = frozenset(),
    *,
    decision: str | None = None,
    answer: str | list[str] | None = None,
    on_step: StepCallback | None = None,
    today: str | None = None,
    enforce_cap: bool = True,
) -> AgentResult | AgentSuspended:
    """Continue a suspended run after the user acts on the paused tool call.

    Confirm suspension (a write): pass `decision` — 'run' (Yes/Always — execute the pending
    write) or 'skip' (No — feed a declined observation). A fresh grant for the tool is the
    caller's job (it adds the name to `grants`), so a later call to the same tool no longer
    suspends. Ask suspension (`ask_user`, Feature 1.11): pass `answer` — the user's reply (one
    string for single-answer, a list for multi-select), fed back as the tool's observation.

    `enforce_cap=False` finishes an approved action's reply even past the daily token cap."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    work = [LlmMessage.model_validate(m) for m in state["messages"]]
    if today:  # the saved date line may be days old
        work = [m for m in work if not (m.role == "system" and (m.content or "").startswith(TODAY_PREFIX))]
        work.insert(1, LlmMessage(role="system", content=today))
    pending = [ToolCall.model_validate(c) for c in state["remaining_calls"]]
    made: list[tuple[str, dict]] = [(name, args) for name, args in state["made"]]
    outcomes: list[tuple[str, bool]] = [(name, ok) for name, ok in state.get("outcomes", [])]
    failures: list[str] = list(state.get("failures", []))
    registry = {t.definition.name: t for t in tools}

    call = pending.pop(0)  # the paused call: a write awaiting confirmation, or an ask awaiting its answer
    made.append((call.name, call.arguments))
    tool = registry.get(call.name)
    barred: set[str] = set()
    if answer is not None:  # ask: the user's answer is the observation
        observation = answer if isinstance(answer, str) else "; ".join(answer)
        outcomes.append((call.name, True))
    elif decision == "run":
        observation, ok = await _run_tool(db, user_id, registry, call.name, call.arguments)
        outcomes.append((call.name, ok))
        if tool is not None and tool.writes and not ok:
            failures.append(observation)
            # Not offered again in this turn: a retry would only ask the user to approve it again.
            barred = {call.name}
            observation += " The user already approved this, so don't try it again; tell them what failed."
    else:
        observation = (
            f"The user declined to run '{call.name}', so it was not performed. That is their answer: "
            "acknowledge it briefly and don't ask about it again."
        )
        outcomes.append((call.name, False))
    work.append(LlmMessage(role="tool", tool_call_id=call.id, content=observation))

    return await _drive(
        db, user_id, work, tools, grants, state["tier"], step=state["step"], pending=pending, made=made,
        outcomes=outcomes, failures=failures, max_steps=state["max_steps"], on_step=on_step,
        enforce_cap=enforce_cap, barred=barred,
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
    outcomes: list[tuple[str, bool]],
    failures: list[str],
    max_steps: int,
    on_step: StepCallback | None = None,
    enforce_cap: bool = True,
    barred: set[str] | None = None,
) -> AgentResult | AgentSuspended:
    assert service.llm_service is not None
    registry = {t.definition.name: t for t in tools}
    tool_defs = [t.definition for t in tools if t.definition.name not in (barred or ())]
    outside = {name for name, t in registry.items() if t.outside}
    redactor = Redactor()  # one token map for every call of this drive; saved run state stays unmasked

    while True:
        # Drain the current assistant turn's tool calls; a write without a grant suspends.
        while pending:
            call = pending[0]
            tool = registry.get(call.name)
            if tool is not None and tool.interrupts:
                return _build_ask_suspension(
                    call, _serialize(work, pending, step, tier, made, outcomes, failures, max_steps), made
                )
            if tool is not None and tool.prepare is not None:
                try:
                    run_transcript.set(work)
                    prepared = await tool.prepare(db, user_id, call.arguments)
                except ToolActionFailed as exc:
                    pending.pop(0)
                    made.append((call.name, call.arguments))
                    outcomes.append((call.name, False))
                    failures.append(str(exc))
                    work.append(LlmMessage(role="tool", tool_call_id=call.id, content=str(exc)))
                    continue
                arguments = {**call.arguments, **prepared.arguments, "ids": prepared.ids}
                call = call.model_copy(update={"arguments": arguments})
                pending[0] = call
                several = len(prepared.ids) > 1
                return AgentSuspended(
                    call.name, call.arguments, prepared.label,
                    _serialize(work, pending, step, tier, made, outcomes, failures, max_steps), tool_calls=made,
                    options=prepared.titles if several else [], multiselect=several, allow_always=False,
                    keep_label=prepared.keep_label,
                )
            if tool is not None and tool.writes and not (tool.always_allowed and call.name in grants):
                return AgentSuspended(
                    call.name, call.arguments,
                    tool.confirm_label(call.arguments) if tool.confirm_label else f"Run {call.name}?",
                    _serialize(work, pending, step, tier, made, outcomes, failures, max_steps), tool_calls=made,
                    allow_always=tool.always_allowed,
                )
            pending.pop(0)
            made.append((call.name, call.arguments))
            if on_step is not None:
                await on_step(call.name)
            observation, ok = await _run_tool(db, user_id, registry, call.name, call.arguments)
            outcomes.append((call.name, ok))
            if tool is not None and tool.writes and not ok:
                failures.append(observation)
            work.append(LlmMessage(role="tool", tool_call_id=call.id, content=observation))

        if step > max_steps:
            break
        result = await _ask_model(
            work, redactor, outside, user_id, tier=tier, tools=tool_defs, tool_choice="auto", enforce_cap=enforce_cap
        )
        step += 1
        if result.stop_reason != "tool_use" or not result.tool_calls:
            if failures:
                return await _verify_reply(
                    work, result.text, failures, tier, step, made, outcomes, user_id, enforce_cap, redactor, outside
                )
            return AgentResult(text=result.text, steps=step, tool_calls=made, tool_outcomes=outcomes)
        work.append(LlmMessage(role="assistant", content=result.text or None, tool_calls=result.tool_calls))
        pending = list(result.tool_calls)

    # Budget exhausted mid-tool-use: one final no-tools call so the user gets a reply, not nothing.
    if failures:
        work.append(LlmMessage(role="system", content=_verify_note(failures)))
    final = await _ask_model(work, redactor, outside, user_id, tier=tier, enforce_cap=enforce_cap)
    return AgentResult(
        text=final.text, steps=max_steps, tool_calls=made, tool_outcomes=outcomes, verified=bool(failures)
    )


async def _ask_model(
    work: list[LlmMessage],
    redactor: Redactor,
    outside: set[str],
    user_id: uuid_pkg.UUID,
    **options: Any,
) -> LlmCompletionResult:
    """One agent model call. Outside tools' results are masked on the way out, and the real values put
    back into the reply and the tool arguments."""
    assert service.llm_service is not None
    names = {call.id: call.name for m in work for call in (m.tool_calls or [])}
    sent, masked = [], []
    for message in work:
        if message.role == "tool" and names.get(message.tool_call_id or "") in outside:
            message = message.model_copy(update={"content": redactor.redact(message.content or "")})
            masked.append(message.content or "")
        sent.append(message)
    audit = {"user_id": user_id, "call_type": "agent", "source_type": "tool_result"}
    if masked:
        await record_pass(redactor, "\n".join(masked), **audit)
    result = await service.llm_service.complete(messages=sent, user_id=user_id, call_type="agent", **options)
    if not redactor.tokens:
        return result
    result = result.model_copy(
        update={
            "text": redactor.restore(result.text or ""),
            "tool_calls": [
                c.model_copy(update={"arguments": redactor.restore_deep(c.arguments)}) for c in result.tool_calls or []
            ],
        }
    )
    await record_reinsertion(redactor, **audit)
    return result


def _verify_note(failures: list[str]) -> str:
    joined = "\n".join(f"- {f}" for f in failures)
    return (
        "Before you reply, verify accuracy. These actions did NOT succeed, so you must not tell the user "
        f"they are done:\n{joined}\n"
        "Rewrite your reply so it never claims a failed action as completed — report honestly what happened "
        "or ask for what's needed. If your reply already handles this correctly, repeat it unchanged."
    )


async def _verify_reply(
    work: list[LlmMessage], draft: str, failures: list[str], tier: LlmTier, step: int,
    made: list[tuple[str, dict]], outcomes: list[tuple[str, bool]], user_id: uuid_pkg.UUID, enforce_cap: bool,
    redactor: Redactor, outside: set[str],
) -> AgentResult:
    """One light self-reflection pass (spec §5): the model re-checks its draft against the
    writes that didn't happen, so the reply can't claim a create/complete that failed."""
    work = [
        *work,
        LlmMessage(role="assistant", content=draft),
        LlmMessage(role="system", content=_verify_note(failures)),
    ]
    verified = await _ask_model(work, redactor, outside, user_id, tier=tier, enforce_cap=enforce_cap)
    return AgentResult(text=verified.text, steps=step, tool_calls=made, tool_outcomes=outcomes, verified=True)


def _build_ask_suspension(call: ToolCall, state: dict[str, Any], made: list[tuple[str, dict]]) -> AgentSuspended:
    """An `ask_user` call: suspend to collect the user's answer. Code caps/cleans the options
    (the id assignment to "1".."n" happens at delivery, FeedOption convention) — the model's
    option count is enforced here, not trusted."""
    args = call.arguments
    multiselect = bool(args.get("multiselect"))
    question = str(args.get("question") or "").strip()
    options = [str(o).strip() for o in (args.get("options") or []) if str(o).strip()][: ASK_MAX_OPTIONS[multiselect]]
    return AgentSuspended(
        tool_name=call.name, arguments=args, label=question, state=state,
        kind="ask", question=question, options=options, multiselect=multiselect, tool_calls=made,
    )


def _serialize(
    work: list[LlmMessage], pending: list[ToolCall], step: int, tier: LlmTier,
    made: list[tuple[str, dict]], outcomes: list[tuple[str, bool]], failures: list[str], max_steps: int,
) -> dict[str, Any]:
    return {
        "messages": [m.model_dump(mode="json") for m in work],
        "remaining_calls": [c.model_dump(mode="json") for c in pending],
        "step": step,
        "tier": tier,
        "made": [[name, args] for name, args in made],
        "outcomes": [[name, ok] for name, ok in outcomes],
        "failures": failures,
        "max_steps": max_steps,
    }


async def _run_tool(
    db: AsyncSession, user_id: uuid_pkg.UUID, registry: dict[str, Tool], name: str, arguments: dict
) -> tuple[str, bool]:
    """Returns `(observation, ok)`. `ok` is False when the tool is unknown, the action could
    not be performed (`ToolActionFailed`), or the handler errored — the harness uses it to
    verify write claims; the model sees `observation` either way."""
    tool = registry.get(name)
    if tool is None:
        return f"Error: unknown tool '{name}'.", False
    try:
        return await tool.handler(db, user_id, arguments), True
    except ToolActionFailed as exc:
        return str(exc), False
    except Exception as exc:
        logger.exception(f"Agent tool '{name}' failed for user {user_id}")
        return f"Error running '{name}': {exc}", False
