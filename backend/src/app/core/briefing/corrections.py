"""Briefing-corrections feedback loop (Feature 1.10.11 §2b). The store is briefing-specific (not the
shared semantic-memory store `load_preferences` reads): standing corrections the user gave on past
briefings, the newest non-invalidated of which feed the next briefing so it learns."""

import uuid as uuid_pkg

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...crud.crud_briefing_corrections import crud_briefing_corrections
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ...schemas.briefing_correction import BriefingCorrectionCreateInternal, BriefingCorrectionRead
from ..config import settings
from ..llm.briefing import classify_briefing_correction
from ..logger import logging

logger = logging.getLogger(__name__)


async def load_briefing_corrections(db: AsyncSession, user_id: uuid_pkg.UUID) -> list[str]:
    """The newest `BRIEFING_CORRECTIONS_LIMIT` non-invalidated corrections, newest first (bounded per
    primitive 6)."""
    result = await crud_briefing_corrections.get_multi(
        db=db,
        user_id=user_id,
        invalidated_at=None,  # FastCRUD treats a None filter as IS NULL (same as notion revoked_at=None)
        sort_columns="created_at",
        sort_orders="desc",
        limit=settings.BRIEFING_CORRECTIONS_LIMIT,
        schema_to_select=BriefingCorrectionRead,
        return_total_count=False,
    )
    return [row["text"] for row in result["data"]]  # type: ignore[union-attr]


async def log_rule_change(db: AsyncSession, user_id: uuid_pkg.UUID, action: str, rule_id: uuid_pkg.UUID) -> None:
    """Decision log for a standing rule being saved or removed: the id only, never its words."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id, conversation_id=None, prompt_version="briefing-rules@2", steps=0, verified=False,
            tools=[{"engine": "briefing_rules", "action": action, "id": str(rule_id)}],
        ),
    )


async def record_briefing_correction(db: AsyncSession, user_id: uuid_pkg.UUID, text: str) -> None:
    """Capture a briefing reply classified as a standing correction (§2b, wired on the agent's
    briefing-reply path)."""
    row = await crud_briefing_corrections.create(
        db=db,
        object=BriefingCorrectionCreateInternal(user_id=user_id, text=text),
        schema_to_select=BriefingCorrectionRead,
    )
    await log_rule_change(db, user_id, "saved", row["id"])


async def capture_briefing_correction(db: AsyncSession, user_id: uuid_pkg.UUID, text: str) -> str | None:
    """A typed briefing reply may carry a standing correction (§2b). Classify it cheaply and, if so,
    record it so the next briefing follows it, and return it so the reply can say so. Best-effort — a
    failure here never breaks the reply."""
    try:
        correction = await classify_briefing_correction(user_id, text)
        if correction:
            await record_briefing_correction(db, user_id, correction)
        return correction
    except Exception:
        logger.exception(f"Briefing correction capture failed for user {user_id}; continuing.")
        return None
