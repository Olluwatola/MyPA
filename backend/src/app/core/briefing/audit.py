"""The two logging services the briefing engine owns (CLAUDE.md four-services mandate), both
metadata-only (1.10.11 §5): a decision-log row per briefing (what it decided — prompt version, draft
+ reflection step count, whether it reflected) and an access-audit row per briefing (what it read —
the whole bounded input set). Redaction is N/A; budget is already captured by 1.14's `record_usage`
on the `call_type="briefing"` calls."""

import uuid as uuid_pkg

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_access_audits import crud_ai_access_audits
from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...schemas.ai_access_audit import AiAccessAuditCreateInternal
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ..llm.briefing import BRIEFING_PROMPT_VERSION

_ENGINE = "briefing"


async def record_briefing_audit(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    *,
    steps: int,
    verified: bool,
) -> None:
    """One decision-log row (the briefing HAS a conversation — the day's conversation it opens — so no
    nullable seam needed) + one access-audit row per briefing. `steps` = 1 draft + 1 reflection = 2
    (0 on a no-LLM quiet day); `verified` = reflected."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id,
            conversation_id=conversation_id,
            prompt_version=BRIEFING_PROMPT_VERSION,
            steps=steps,
            verified=verified,
            tools=[{"engine": _ENGINE, "reflected": verified}],
        ),
    )
    await crud_ai_access_audits.create(
        db=db,
        object=AiAccessAuditCreateInternal(
            user_id=user_id,
            actor=_ENGINE,
            source_type="briefing_inputs",  # the whole bounded set (tasks/goals/calendar/prefs/corrections)
            source_id=None,  # no single source id
            purpose="briefing_composition",
        ),
    )
