"""The two logging services the scouring engine owns (CLAUDE.md four-services mandate), both
metadata-only, mirroring the briefing's `record_briefing_audit`. Scouring makes no LLM call
(plan §1 call 2), so redaction and LLM-budget are N/A; the decision log and the PHI/PII access
audit are still required because "Scouring suggestion and outcome" is an auditability requirement
(PRD §6/§7). The chosen outcome lives on the resolved message, not here.
"""

import uuid as uuid_pkg
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_access_audits import crud_ai_access_audits
from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...schemas.ai_access_audit import AiAccessAuditCreateInternal
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal

# No LLM, but the decision log still wants a version string (parity with the other engines, D-11).
SCOURING_PROMPT_VERSION = "scouring@1"
_ENGINE = "scouring"


async def record_scouring_audit(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    *,
    gap_start: datetime,
    gap_end: datetime,
    option_count: int,
) -> None:
    """One decision-log row (what scouring offered — the gap window + option count; no model steps)
    and one access-audit row (what it read — the user's tasks + calendar) per sent suggestion."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id,
            conversation_id=conversation_id,
            prompt_version=SCOURING_PROMPT_VERSION,
            steps=0,  # deterministic, no model call
            verified=False,
            tools=[
                {
                    "engine": _ENGINE,
                    "gap_start": gap_start.isoformat(),
                    "gap_end": gap_end.isoformat(),
                    "options": option_count,
                }
            ],
        ),
    )
    await crud_ai_access_audits.create(
        db=db,
        object=AiAccessAuditCreateInternal(
            user_id=user_id,
            actor=_ENGINE,
            source_type="scouring_inputs",  # the bounded read set (open tasks + the calendar window)
            source_id=None,
            purpose="scouring_scan",
        ),
    )
