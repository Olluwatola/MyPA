"""The one logging service the horizon-guess engine owns (CLAUDE.md four-services mandate): a
metadata-only `ai_decision_log` row per completed guess — horizon set, whether the `target_date`
short-circuit decided it, prompt version, tier — never any goal content. This engine runs from a
background job with no conversation, so it writes a null-conversation row (the column is nullable,
b9f3d1a704e8).

The other three services are N/A here: redaction and PHI/PII-access audits don't apply to a
single-user own-data field guess that reads only this user's own goals and preferences (no
cross-record or external fetch); budget is captured by 1.14's `record_usage` on the `medium` call
(the short-circuit spends nothing)."""

import uuid as uuid_pkg

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ..llm.goal_horizon_guess import GOAL_HORIZON_GUESS_PROMPT_VERSION

_ENGINE = "goal_horizon_guess"


async def record_goal_horizon_decision(
    db: AsyncSession, user_id: uuid_pkg.UUID, *, horizon: str, short_circuited: bool
) -> None:
    """`steps` = 0 when the date short-circuit decided it (no model step), else 1 (one-shot, no
    reflection — Tola). `verified` is always False: this engine does no self-critique pass."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id,
            conversation_id=None,
            prompt_version=GOAL_HORIZON_GUESS_PROMPT_VERSION,
            steps=0 if short_circuited else 1,
            verified=False,
            tools=[{"engine": _ENGINE, "horizon": horizon, "short_circuited": short_circuited, "tier": "medium"}],
        ),
    )
