"""Build a scouring suggestion's content, payload and options from a free gap and the bucketed
candidates (Feature 1.12). Pure and deterministic — fixed copy, no LLM (plan §1 call 2). Code
assigns the option ids "1".."n" (FeedOption convention, never the AI), and Rest is always last.
"""

import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from ...schemas.message import FeedOption, ScouringPayload
from .candidates import AMBIENT_POOL

SCOURING_INTRO = "I noticed you have some free time coming up — want to use it for one of these, or just rest?"
REST_LABEL = "Just rest"


def _ambient_suggestion(gap_start: datetime) -> str:
    """A static wellness line for the ambient slot when no passive task fits; varied by the gap hour
    so repeated gaps don't always show the same one."""
    return AMBIENT_POOL[gap_start.hour % len(AMBIENT_POOL)]


def compose_scouring(
    gap_start: datetime, gap_end: datetime, buckets: dict[str, dict[str, Any] | None]
) -> tuple[str, ScouringPayload, list[FeedOption]]:
    """`(content, payload, options)`. One option per non-empty effort bucket (deep, light, then the
    passive/ambient slot — a passive task if one fits, else a wellness line), plus an always-present
    Rest. `payload.option_tasks` maps each option id to its task id (None for the ambient wellness
    line and for Rest). At most 4 options by construction (3 buckets + Rest)."""
    options: list[FeedOption] = []
    option_tasks: dict[str, uuid_pkg.UUID | None] = {}

    def add(label: str, task_id: uuid_pkg.UUID | None) -> None:
        option_id = str(len(options) + 1)
        options.append(FeedOption(id=option_id, label=label))
        option_tasks[option_id] = task_id

    for task in (buckets["deep"], buckets["light"]):
        if task is not None:
            add(task["title"], task["id"])
    ambient = buckets["ambient"]
    if ambient is not None:
        add(ambient["title"], ambient["id"])
    else:
        add(_ambient_suggestion(gap_start), None)  # wellness fallback — only alongside a real task
    add(REST_LABEL, None)

    payload = ScouringPayload(gap_start=gap_start, gap_end=gap_end, option_tasks=option_tasks)
    return SCOURING_INTRO, payload, options
