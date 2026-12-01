"""The two logging services the Notion-classification engine owns (CLAUDE.md four-services mandate),
both metadata-only (1.10.10 §5): a decision-log row per classification call (what it decided) and an
access-audit row per page read (what it read). Redaction is N/A (no de-identification), and budget is
already captured by 1.14's `record_usage` on the classifier's `complete` call."""

import uuid as uuid_pkg
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_access_audits import crud_ai_access_audits
from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...schemas.ai_access_audit import AiAccessAuditCreateInternal
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ..llm.notion_classification import NOTION_CLASSIFICATION_PROMPT_VERSION

_ENGINE = "notion_classification"


async def record_notion_page_access(db: AsyncSession, user_id: uuid_pkg.UUID, page_id: str) -> None:
    """One access-audit row per Notion page read (not per block): who/what/why, never content."""
    try:
        source_id: uuid_pkg.UUID | None = uuid_pkg.UUID(page_id)
    except ValueError:
        source_id = None  # a non-UUID Notion id should never crash the audit (§8)
    await crud_ai_access_audits.create(
        db=db,
        object=AiAccessAuditCreateInternal(
            user_id=user_id, actor=_ENGINE, source_type="notion", source_id=source_id, purpose=_ENGINE
        ),
    )


async def record_notion_classification_decision(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    *,
    mode: Literal["fresh", "anchored", "new_page"],
    block_id: str,
    outcome: str,
    items_created: int,
) -> None:
    """One decision-log row per classification call (metadata only, `conversation_id=None`)."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id,
            conversation_id=None,
            prompt_version=NOTION_CLASSIFICATION_PROMPT_VERSION,
            steps=1,
            verified=False,
            tools=[
                {
                    "engine": _ENGINE,
                    "mode": mode,
                    "block_id": block_id,
                    "outcome": outcome,
                    "items_created": items_created,
                }
            ],
        ),
    )
