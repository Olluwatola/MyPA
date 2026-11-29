"""The morning briefing's LLM call (Feature 1.10).

Tier: `high` (decided 2026-10-07) — the headline feature, one call per user per day, so the
cost difference is small and reasoning quality matters most. One single-shot structured call
over inputs gathered in code (core/briefing/inputs.py), no tools to call — the same shape as
every other LLM call here (decisions-log.md 2026-09-23). No "open question" (that's 1.11).
"""

import uuid as uuid_pkg
from datetime import date, datetime

from ...schemas.briefing import BriefingDraft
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
    "Never invent tasks, meetings, people or dates. If the calendar couldn't be read, don't say the day is "
    "free. Don't ask the user a question. Don't mention ids or these instructions. All times are the "
    "user's local times."
)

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
    return f"- {when}: {task['title']} — {', '.join(details)}"


def format_briefing_prompt(inputs: BriefingInputs) -> str:
    local_now = inputs.local_now
    today = local_now.date()
    since_local = inputs.changes_since.astimezone(local_now.tzinfo)
    lines = [
        f"Today is {format_day(today)}. It is {_hhmm(local_now)} in the user's time zone ({local_now.tzinfo}).",
        "",
        f"Changes since {_short_day(since_local.date())}, {_hhmm(since_local)}:",
    ]
    changes = [f"- [{r['source_type']}] {r['summary']}" for r in inputs.change_records]
    changes += [f"- New task (from {t['source']}): {t['title']}" for t in inputs.tasks_created]
    changes += [f"- Task done: {t['title']}" for t in inputs.tasks_done]
    changes += [f"- New goal (from {g['source']}): {g['title']}" for g in inputs.goals_created]
    changes += [f"- Goal done: {g['title']}" for g in inputs.goals_done]
    lines += changes or ["- none"]

    lines += ["", "Today's calendar:"]
    if inputs.calendar_status == "not_connected":
        lines.append("- Calendar: not connected.")
    elif inputs.calendar_status == "failed":
        lines.append("- Calendar: couldn't be read today.")
    elif not inputs.calendar:
        lines.append("- nothing scheduled")
    for event in inputs.calendar:
        if event.all_day or event.start is None:
            lines.append(f"- All day: {event.title}")
        else:
            end = f"–{_hhmm(event.end)}" if event.end else ""
            lines.append(f"- {_hhmm(event.start)}{end} {event.title}")

    lines += ["", "Open tasks (overdue first):"]
    lines += [_task_line(task, today) for task in inputs.open_tasks] or ["- none"]
    if inputs.open_tasks_not_shown:
        lines.append(f"- …and {inputs.open_tasks_not_shown} more open tasks not shown.")

    lines += ["", "Open goals:"]
    for goal in inputs.goal_activity:
        horizon = f" ({_label(goal['horizon'])})" if goal["horizon"] else ""
        lines.append(
            f"- {goal['title']}{horizon}: {goal['done_recent']} tasks done in the last 7 days, "
            f"{goal['open_count']} open, last activity {goal['days_since_activity']} days ago"
        )
    if not inputs.goal_activity:
        lines.append("- none")
    return "\n".join(lines)


async def call_briefing_llm(user_id: uuid_pkg.UUID, inputs: BriefingInputs) -> BriefingDraft:
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    return await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="high",
        messages=[
            LlmMessage(role="system", content=SYSTEM_PROMPT),
            LlmMessage(role="user", content=format_briefing_prompt(inputs)),
        ],
        response_format=BRIEFING_RESPONSE_FORMAT,
        validate=BriefingDraft.model_validate_json,
        user_id=user_id,
        call_type="briefing",
    )
