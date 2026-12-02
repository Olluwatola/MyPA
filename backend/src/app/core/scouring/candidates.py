"""Pick the open tasks a scouring suggestion offers (Feature 1.12). Pure, no I/O.

The dimension being varied is EFFORT, not urgency (PRD §5.8): bucket open tasks by `effort_level`
into one deep-focus, one light-focus and one passive ("ambient") slot, and within a bucket the
higher-`urgency` task wins. When no passive task fits, the ambient slot falls back to a small static
wellness pool, so the user always has a gentle non-task option besides Rest.

shortcut: `Task` has no duration field, so the candidate isn't sized to the gap — a 30-min and a
2-hr gap offer the same deep-focus task (plan §1 call 4). Add a duration/estimate and gap-fit if it
bites.
"""

from typing import Any

URGENCY_RANK = {"high": 3, "medium": 2, "low": 1}

# Generic, non-task ambient suggestions for when no passive task fits (PRD allows this).
AMBIENT_POOL = [
    "Take a short walk and stretch your legs",
    "Step away from screens for a few minutes",
    "Grab some water and rest your eyes",
]


def _highest_urgency(tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The highest-urgency task; ties go to the first (the loader hands them newest/soonest first)."""
    return max(tasks, key=lambda task: URGENCY_RANK.get(task["urgency"], 0)) if tasks else None


def bucket_candidates(open_tasks: list[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    """`{"deep", "light", "ambient"}` — each the chosen task for that effort bucket, or None when the
    bucket is empty (the caller fills an empty `ambient` from AMBIENT_POOL)."""
    by_effort: dict[str, list[dict[str, Any]]] = {"deep_focus": [], "light_focus": [], "passive": []}
    for task in open_tasks:
        effort = task.get("effort_level")
        if effort in by_effort:
            by_effort[effort].append(task)
    return {
        "deep": _highest_urgency(by_effort["deep_focus"]),
        "light": _highest_urgency(by_effort["light_focus"]),
        "ambient": _highest_urgency(by_effort["passive"]),
    }
