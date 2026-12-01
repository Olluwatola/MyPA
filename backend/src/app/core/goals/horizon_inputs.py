"""The horizon matrix (1.10.13 fix 1): the bounded context the one `medium` horizon guess needs,
gathered in code first — only assembled when the `target_date` short-circuit
(goal_horizon_guess.horizon_from_target_date) didn't already decide the horizon.

Mirrors the briefing gatherer: reads only, every list capped (`GoalHorizonSettings` +
`load_open_goals`'s own cap), ends with a commit so the read transaction doesn't stay open ("idle
in transaction") through the LLM call that follows. The structural twin of 1.10.12's priority
matrix; a shared "contextual field-guess" base is a clean later extraction, not built here (YAGNI).
"""

import uuid as uuid_pkg
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..llm.context import load_preferences
from .context import load_open_goals


@dataclass(frozen=True)
class GoalHorizonInputs:
    preferences: list[str]
    other_goals: list[dict[str, Any]]  # the user's OTHER open goals + their horizons (self excluded)


async def gather_goal_horizon_inputs(
    db: AsyncSession, user_id: uuid_pkg.UUID, goal_id: uuid_pkg.UUID
) -> GoalHorizonInputs:
    preferences = (await load_preferences(db, user_id))[: settings.GOAL_HORIZON_PREFERENCES_LIMIT]
    other_goals = [goal for goal in await load_open_goals(db, user_id) if goal["id"] != goal_id]
    await db.commit()
    return GoalHorizonInputs(preferences=preferences, other_goals=other_goals)


def render_horizon_matrix(inputs: GoalHorizonInputs) -> str:
    """The matrix as prompt text — the user's preferences and how they classified their other
    goals (their own sense of short vs long, doubling as the past-choices feedback loop). Empty
    string when there's nothing to add, so the prompt stays minimal."""
    blocks: list[str] = []
    if inputs.preferences:
        blocks.append("Learned preferences:\n" + "\n".join(f"- {pref}" for pref in inputs.preferences))
    classified = [goal for goal in inputs.other_goals if goal.get("horizon")]
    if classified:
        blocks.append(
            "The user's other goals and how they classified them:\n"
            + "\n".join(f"- {goal['title']} ({goal['horizon'].replace('_', ' ')})" for goal in classified)
        )
    return "\n\n".join(blocks)
