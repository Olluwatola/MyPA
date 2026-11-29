"""Token + cost usage totals (Feature 1.14).

Self-service: a caller reads their own today/month totals and per-tier/model breakdown.
Superusers may read any user's (``?user_id=``) for billing/support. The ledger itself is written
in-process by the LLM gateway (core/llm/usage.py) — there is no write route."""

import uuid as uuid_pkg
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.db.database import async_get_db
from ...core.exceptions.http_exceptions import ForbiddenException
from ...core.llm.usage import summarize_month, summarize_today
from ...schemas.llm_usage import UsageSummaryRead
from ..dependencies import get_current_user

router = APIRouter(prefix="/usage", tags=["usage"])


@router.get("", response_model=UsageSummaryRead, status_code=200)
async def read_usage(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
    user_id: uuid_pkg.UUID | None = None,
) -> UsageSummaryRead:
    """`user_id` defaults to the caller. A caller may only query another user's usage if they are
    a superuser — otherwise 403."""
    target_id = current_user["id"]
    if user_id is not None and user_id != current_user["id"]:
        if not current_user["is_superuser"]:
            raise ForbiddenException("You do not have access to this user's usage.")
        target_id = user_id

    return UsageSummaryRead(
        user_id=target_id,
        today=await summarize_today(db, target_id),
        month=await summarize_month(db, target_id),
    )
