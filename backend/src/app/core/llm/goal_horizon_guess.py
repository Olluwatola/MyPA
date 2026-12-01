"""The manual-create AI guess: fills a manually-created goal's empty `horizon` in the background
(core/goals/jobs.py), enriched into a horizon-matrix engine (1.10.13, engine #10).

Tier: `medium`, the same as the task guess — picking one of two words for one short goal is a far
smaller job than full memory extraction, and a wrong guess is cheap (a visible value the user can
change). A decisive `target_date` short-circuits the model entirely (`horizon_from_target_date`),
so only a dateless goal reaches the LLM, which also sees the user's other goals + their horizons as
the user's own sense of short vs long.
"""

import uuid as uuid_pkg
from datetime import date

from ...schemas.goal import GoalHorizonGuess
from ..config import settings
from ..goals.horizon_inputs import GoalHorizonInputs, render_horizon_matrix
from . import service
from .provider import LlmMessage, LlmProviderResponseFormat
from .validation_retry import run_with_validation_retry

GOAL_HORIZON_GUESS_PROMPT_VERSION = "goal_horizon_guess@1"  # D-11

SYSTEM_PROMPT = (
    "You estimate whether ONE goal a user just typed into their personal assistant app is "
    "short_term (roughly within the next few months, or a concrete near deliverable) or long_term "
    "(ongoing, or a year or more away). Use the user's other goals and how they classified them as "
    "their own sense of short vs long, and their preferences as context. Return the horizon together "
    "with a one-line grounded reason citing what decided it (e.g. 'long_term — no date set and an "
    "ongoing aim'). If you genuinely can't tell, leave horizon out."
)

GOAL_HORIZON_GUESS_RESPONSE_FORMAT = LlmProviderResponseFormat(
    name="guess_goal_horizon", schema_=GoalHorizonGuess.model_json_schema()
)


def horizon_from_target_date(target_date: date, today: date) -> GoalHorizonGuess:
    """The cheap structural win: a set target_date is the strongest signal, so derive the horizon in
    code — within `GOAL_HORIZON_SHORT_TERM_MONTHS` calendar months → short_term, else long_term —
    with no model call and no token spend. An already-passed date counts as short_term (overdue)."""
    months = settings.GOAL_HORIZON_SHORT_TERM_MONTHS
    months_ahead = (target_date.year - today.year) * 12 + (target_date.month - today.month)
    if months_ahead < months:
        reason = f"short_term — target date within ~{months} months"
        return GoalHorizonGuess(horizon="short_term", horizon_reason=reason)
    reason = f"long_term — target date ~{months} months or more away"
    return GoalHorizonGuess(horizon="long_term", horizon_reason=reason)


async def call_goal_horizon_guess_llm(
    user_id: uuid_pkg.UUID, title: str, description: str | None, inputs: GoalHorizonInputs
) -> GoalHorizonGuess:
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    lines = [f"Title: {title}"]
    if description:
        lines.append(f"Description: {description}")
    matrix = render_horizon_matrix(inputs)
    if matrix:
        lines.append("\n" + matrix)
    return await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="medium",
        messages=[LlmMessage(role="system", content=SYSTEM_PROMPT), LlmMessage(role="user", content="\n".join(lines))],
        response_format=GOAL_HORIZON_GUESS_RESPONSE_FORMAT,
        validate=GoalHorizonGuess.model_validate_json,
        user_id=user_id,
        call_type="goal_horizon_guess",
    )
