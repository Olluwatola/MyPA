"""The manual-create AI guess: fills a manually-created task's empty `urgency` and/or
`effort_level` in the background (core/tasks/jobs.py).

Since 1.10.12 this is a contextual prioritization engine (engine-9 fixes), kept one-shot and
cheap: the guess sees the user's preferences, how they've rated before, their goals + goal health,
and the surrounding deadline/calendar pile, and returns a short grounded reason per rated field.

Tier: `medium`, not `high` — still a small job, and a wrong guess is cheap (a visible default the
user can change). Kept at `medium` rather than local `low` because the call now carries real
context (preferences, goals, the task pile), unlike the old bare two-field guess (D-11; the earlier
"low is Ollama, not installed / N-11" note is obsolete — Ollama is wired across all tiers).
"""

import uuid as uuid_pkg
from collections.abc import Mapping
from typing import Any

from ...schemas.task import TaskFieldGuess
from ..tasks.priority_inputs import TaskPriorityInputs
from . import service
from .provider import LlmMessage, LlmProviderResponseFormat
from .validation_retry import run_with_validation_retry

# Versioned prompt (D-11), recorded on the decision-log row — same single-constant shape as
# EXTRACTION_PROMPT_VERSION / BRIEFING_PROMPT_VERSION.
TASK_FIELD_GUESS_PROMPT_VERSION = "task_field_guess@2"

SYSTEM_PROMPT = (
    "You estimate missing priority fields for ONE task a user just typed into their personal "
    "assistant app. You are given context: the user's preferences, how they've rated past tasks by "
    "hand, their goals and goal health, their other open tasks, and the calendar load around the "
    "due date. Judge the task's priority RELATIVE to that pile — a task competing with a same-day "
    "deadline or serving an active-but-stalled important goal is more urgent than one sitting alone. "
    "Only fill the fields you are asked for. Urgency is low, medium or high: use high only for real "
    "time pressure or importance, low for clearly optional/someday items, otherwise medium. Effort "
    "level is deep_focus (needs sustained concentration), light_focus (routine, needs some attention) "
    "or passive (can be done absent-mindedly). For each field you fill, set its matching `*_reason` to "
    "ONE short grounded sentence citing the specific context that drove it (e.g. 'competes with the "
    "invoice due the same day'). If you genuinely can't tell a field, leave both it and its reason out."
)

TASK_FIELD_GUESS_RESPONSE_FORMAT = LlmProviderResponseFormat(
    name="guess_task_fields", schema_=TaskFieldGuess.model_json_schema()
)


def _render_inputs(task: Mapping[str, Any], fields: list[str], inputs: TaskPriorityInputs) -> str:
    lines = ["The task:", f"Title: {task['title']}"]
    if task["description"]:
        lines.append(f"Description: {task['description']}")
    if task["due_date"]:
        lines.append(f"Due date: {task['due_date'].isoformat()}")
    lines.append(f"Fields to fill: {', '.join(fields)}")

    if inputs.preferences:
        lines.append("\nUser preferences:\n" + "\n".join(f"- {p}" for p in inputs.preferences))

    if inputs.past_ratings:
        lines.append("\nHow this user has rated past tasks by hand:")
        for row in inputs.past_ratings:
            chosen = ", ".join(
                f"{field}={row[field]}" for field in ("urgency", "effort_level") if row[field] is not None
            )
            lines.append(f"- {row['title']} ({chosen})")

    if inputs.goal_activity:
        lines.append("\nGoals (with recent activity):")
        for goal in inputs.goal_activity:
            lines.append(
                f"- {goal['title']} [{goal['horizon']}]: {goal['open_count']} open, "
                f"{goal['done_recent']} done recently, {goal['days_since_activity']}d since activity"
            )

    if inputs.open_tasks:
        lines.append("\nOther open tasks (the pile this task competes with):")
        for row in inputs.open_tasks:
            due = f", due {row['due_date'].isoformat()}" if row["due_date"] else ""
            goal_note = f", goal: {row['goal_title']}" if row["goal_title"] else ""
            lines.append(f"- {row['title']} (urgency {row['urgency']}{due}{goal_note})")
        if inputs.open_tasks_not_shown:
            lines.append(f"- …and {inputs.open_tasks_not_shown} more not shown")

    if inputs.calendar:
        lines.append("\nCalendar load around the due date:")
        for event in inputs.calendar:
            when = "all day" if event.all_day or not event.start else f"at {event.start.strftime('%H:%M')}"
            lines.append(f"- {event.title} ({when})")

    return "\n".join(lines)


async def call_task_field_guess_llm(
    task: Mapping[str, Any], fields: list[str], inputs: TaskPriorityInputs, today: str = ""
) -> TaskFieldGuess:
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    user_id: uuid_pkg.UUID = task["user_id"]
    return await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="medium",
        messages=[
            LlmMessage(role="system", content=f"{SYSTEM_PROMPT}\n{today}".rstrip()),
            LlmMessage(role="user", content=_render_inputs(task, fields, inputs)),
        ],
        response_format=TASK_FIELD_GUESS_RESPONSE_FORMAT,
        validate=TaskFieldGuess.model_validate_json,
        user_id=user_id,
        call_type="task_field_guess",
    )
