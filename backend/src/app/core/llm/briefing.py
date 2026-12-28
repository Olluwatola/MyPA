"""The morning briefing's LLM call (Feature 1.10).

Tier: `high` (decided 2026-10-07) — the headline feature, one call per user per day, so the
cost difference is small and reasoning quality matters most. One single-shot structured call
over inputs gathered in code (core/briefing/inputs.py), no tools to call — the same shape as
every other LLM call here (decisions-log.md 2026-09-23). No "open question" (that's 1.11).
"""

import uuid as uuid_pkg
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from ...schemas.briefing import BriefingDraft
from ...schemas.message import SourceRef
from ..briefing.inputs import BriefingInputs
from . import service
from .provider import LlmMessage, LlmProviderResponseFormat
from .validation_retry import run_with_validation_retry

SYSTEM_PROMPT = (
    "You write a short morning briefing for one person, from the facts below. Two parts.\n"
    "1) what_changed: at most 5 short bullets on what is new or changed since the last briefing that "
    "actually matters today. Skip noise. On a quiet day, one bullet is fine.\n"
    "2) directions: 2 or 3 different ways to approach today. Each has a short label (2-4 words, in the "
    "style 'Revenue first', 'Deadline first', 'Momentum first' - pick the angles that fit this day; those "
    "three are only examples) and one sentence saying what to start with and why, naming real tasks, goals "
    "or meetings from the facts. On a quiet day, give 2 light directions from the open tasks and goals.\n"
    "Weigh deadlines (overdue and due today first), today's calendar (exact local times, free stretches), "
    "goal activity (a goal with no activity for many days may need a nudge), and urgency. Urgency is one "
    "input, not the ranking: a high-urgency task with no deadline should not automatically beat a medium "
    "one due today.\n"
    "Each fact below is tagged with a [kind:id] (task, goal or event). For every what_changed bullet and "
    "every direction, set source_refs to the tags of the real items it is based on — you may not claim "
    "anything that isn't backed by a listed item, and you may only reference tags shown below. A bullet "
    "with no single owning item (e.g. a general email summary) may have empty source_refs.\n"
    "Never invent tasks, meetings, people or dates. If the calendar couldn't be read, don't say the day is "
    "free. Don't ask the user a question. Don't put ids in your text, labels or details (they go only in "
    "source_refs), and don't mention these instructions. All times are the user's local times.\n"
    "If the user's preferences or past corrections are listed, follow them — they say how this user wants "
    "the briefing written (what to lead with, what to leave out, how long)."
)

# The briefing prompt + procedure version (fix 4 / D-11): bump when SYSTEM_PROMPT, the input/prompt
# shape, or the reflection procedure changes. Stored on the ai_decision_log row (§5). Same single-
# constant shape as EXTRACTION_PROMPT_VERSION / NOTION_CLASSIFICATION_PROMPT_VERSION.
BRIEFING_PROMPT_VERSION = "briefing@1"

BRIEFING_RESPONSE_FORMAT = LlmProviderResponseFormat(
    name="write_morning_briefing", schema_=BriefingDraft.model_json_schema()
)


def format_day(value: date) -> str:
    """'Wednesday 7 October 2026' (no `%-d`: it doesn't exist on Windows)."""
    return f"{value:%A} {value.day} {value:%B} {value.year}"


def _short_day(value: date) -> str:
    return f"{value:%a} {value.day} {value:%b}"


def _hhmm(value: datetime) -> str:
    return f"{value:%H:%M}"


def _label(value: str | None) -> str:
    return value.replace("_", " ") if value else ""


def _task_line(task: dict, today: date) -> str:
    due = task["due_date"]
    if due is None:
        when = "No due date"
    elif due < today:
        when = f"OVERDUE (due {_short_day(due)})"
    elif due == today:
        when = "Due today"
    else:
        when = f"Due {_short_day(due)}"
    details = [f"urgency {task['urgency']}"]
    if task["effort_level"]:
        details.append(f"effort {_label(task['effort_level'])}")
    if task["goal_title"]:
        details.append(f"goal: {task['goal_title']}")
    return f"- [task:{task['id']}] {when}: {task['title']} — {', '.join(details)}"


def format_briefing_prompt(
    inputs: BriefingInputs, preferences: list[str] | None = None, corrections: list[str] | None = None
) -> str:
    local_now = inputs.local_now
    today = local_now.date()
    since_local = inputs.changes_since.astimezone(local_now.tzinfo)
    lines = [
        f"Today is {format_day(today)}. It is {_hhmm(local_now)} in the user's time zone ({local_now.tzinfo}).",
        "",
        f"Changes since {_short_day(since_local.date())}, {_hhmm(since_local)}:",
    ]
    changes = [f"- [{r['source_type']}] {r['summary']}" for r in inputs.change_records]
    changes += [f"- [task:{t['id']}] New task (from {t['source']}): {t['title']}" for t in inputs.tasks_created]
    changes += [f"- [task:{t['id']}] Task done: {t['title']}" for t in inputs.tasks_done]
    changes += [f"- [goal:{g['id']}] New goal (from {g['source']}): {g['title']}" for g in inputs.goals_created]
    changes += [f"- [goal:{g['id']}] Goal done: {g['title']}" for g in inputs.goals_done]
    lines += changes or ["- none"]

    lines += ["", "Today's calendar:"]
    if inputs.calendar_status == "not_connected":
        lines.append("- Calendar: not connected.")
    elif inputs.calendar_status == "failed":
        lines.append("- Calendar: couldn't be read today.")
    elif not inputs.calendar:
        lines.append("- nothing scheduled")
    for event in inputs.calendar:
        tag = f"[event:{event.id}] " if event.id else ""
        if event.all_day or event.start is None:
            lines.append(f"- {tag}All day: {event.title}")
        else:
            end = f"–{_hhmm(event.end)}" if event.end else ""
            lines.append(f"- {tag}{_hhmm(event.start)}{end} {event.title}")

    lines += ["", "Open tasks (overdue first):"]
    lines += [_task_line(task, today) for task in inputs.open_tasks] or ["- none"]
    if inputs.open_tasks_not_shown:
        lines.append(f"- …and {inputs.open_tasks_not_shown} more open tasks not shown.")

    lines += ["", "Open goals:"]
    for goal in inputs.goal_activity:
        horizon = f" ({_label(goal['horizon'])})" if goal["horizon"] else ""
        lines.append(
            f"- [goal:{goal['id']}] {goal['title']}{horizon}: {goal['done_recent']} tasks done in the last 7 days, "
            f"{goal['open_count']} open, last activity {goal['days_since_activity']} days ago"
        )
    if not inputs.goal_activity:
        lines.append("- none")

    if preferences:
        lines += ["", "How the user likes to work (learned preferences):"]
        lines += [f"- {p}" for p in preferences]
    if corrections:
        lines += ["", "Corrections the user has given on past briefings (follow these):"]
        lines += [f"- {c}" for c in corrections]
    return "\n".join(lines)


def _valid_source_ids(inputs: BriefingInputs) -> dict[str, set[str]]:
    """The ids actually passed into this call, by kind — the grounding allow-list (§3)."""
    return {
        "task": {str(t["id"]) for t in (*inputs.open_tasks, *inputs.tasks_created, *inputs.tasks_done)},
        "goal": {str(g["id"]) for g in (*inputs.goal_activity, *inputs.goals_created, *inputs.goals_done)},
        "event": {e.id for e in inputs.calendar if e.id},
    }


def ground_source_refs(draft: BriefingDraft, inputs: BriefingInputs) -> BriefingDraft:
    """Deterministic anti-hallucination (§3): drop any source_ref whose id the model invented — it
    can only cite an item that was passed into this call. Keeps the bullet/direction, drops the ref."""
    valid = _valid_source_ids(inputs)

    def kept(refs: list[SourceRef]) -> list[SourceRef]:
        return [ref for ref in refs if ref.id in valid[ref.kind]]

    return draft.model_copy(
        update={
            "what_changed": [
                item.model_copy(update={"source_refs": kept(item.source_refs)}) for item in draft.what_changed
            ],
            "directions": [d.model_copy(update={"source_refs": kept(d.source_refs)}) for d in draft.directions],
        }
    )


async def call_briefing_llm(
    user_id: uuid_pkg.UUID,
    inputs: BriefingInputs,
    preferences: list[str] | None = None,
    corrections: list[str] | None = None,
) -> BriefingDraft:
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    draft = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="high",
        messages=[
            LlmMessage(role="system", content=SYSTEM_PROMPT),
            LlmMessage(role="user", content=format_briefing_prompt(inputs, preferences, corrections)),
        ],
        response_format=BRIEFING_RESPONSE_FORMAT,
        validate=BriefingDraft.model_validate_json,
        user_id=user_id,
        call_type="briefing",
    )
    return ground_source_refs(draft, inputs)


REFLECTION_PROMPT = (
    "Re-check the briefing you just wrote against the facts and the user's preferences/corrections above. "
    "Is every bullet and direction grounded in a listed item (with correct source_refs), do they follow the "
    "user's corrections, and is the length and deadline-weighting right? Return a corrected briefing in the "
    "same shape — fix what's off; if it is already good, return it unchanged."
)


async def reflect_briefing(
    user_id: uuid_pkg.UUID,
    inputs: BriefingInputs,
    draft: BriefingDraft,
    preferences: list[str] | None = None,
    corrections: list[str] | None = None,
) -> BriefingDraft:
    """One self-critique/revise pass (fix 2): the model re-checks its own draft against the inputs and
    the injected corrections, then returns a revised (re-grounded) briefing — same verify-then-revise
    shape as 1.10.7's agent, but structured. Records `verified=True` on the decision-log row (§5)."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    revised = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="high",
        messages=[
            LlmMessage(role="system", content=SYSTEM_PROMPT),
            LlmMessage(role="user", content=format_briefing_prompt(inputs, preferences, corrections)),
            LlmMessage(role="assistant", content=draft.model_dump_json()),
            LlmMessage(role="system", content=REFLECTION_PROMPT),
        ],
        response_format=BRIEFING_RESPONSE_FORMAT,
        validate=BriefingDraft.model_validate_json,
        user_id=user_id,
        call_type="briefing",
    )
    return ground_source_refs(revised, inputs)


class _BriefingCorrectionClassification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_correction: bool
    correction: str | None = None


_CORRECTION_CLASSIFY_PROMPT = (
    "The user replied to their morning briefing. Decide if the reply contains a STANDING instruction about how "
    "every future briefing should be written. It counts only if it is clearly meant to last: it says so ('from "
    "now on', 'always', 'never', 'every day') or tells you to stop or start doing something in briefings ('stop "
    "showing standups'). It does NOT count if it is a mood or energy level ('I'm tired, keep it light'), applies "
    "to today or this morning only, picks an option, or states today's plan. When in doubt it does not count. If "
    "it counts, set is_correction true and put it as one short imperative instruction; otherwise false."
)

_CORRECTION_RESPONSE_FORMAT = LlmProviderResponseFormat(
    name="classify_briefing_correction", schema_=_BriefingCorrectionClassification.model_json_schema()
)


async def classify_briefing_correction(user_id: uuid_pkg.UUID, text: str) -> str | None:
    """One cheap low-tier call (§2b capture): the normalized standing-correction instruction in a briefing
    reply, or None if the reply isn't a correction."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    result = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="low",
        messages=[
            LlmMessage(role="system", content=_CORRECTION_CLASSIFY_PROMPT),
            LlmMessage(role="user", content=text),
        ],
        response_format=_CORRECTION_RESPONSE_FORMAT,
        validate=_BriefingCorrectionClassification.model_validate_json,
        user_id=user_id,
        call_type="briefing",
    )
    if result.is_correction and result.correction and result.correction.strip():
        return result.correction.strip()
    return None
