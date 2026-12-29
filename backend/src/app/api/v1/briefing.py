"""Morning briefing (Feature 1.10): today's briefing and the briefing settings the Settings
screen (F1.7) needs (open item N-34). The briefing itself is made by the worker
(core/briefing/jobs.py) and lives in the feed (`GET /feed`)."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.briefing.context import load_todays_briefing
from ...core.briefing.schedule import next_briefing_at
from ...core.db.database import async_get_db
from ...core.utils.etag import with_etag
from ...crud.crud_users import crud_users
from ...schemas.briefing import BriefingSettingsRead, BriefingSettingsUpdate, TodayBriefingRead
from ..dependencies import get_current_user

router = APIRouter(prefix="/briefing", tags=["briefing"])

SETTINGS_FIELDS = (
    "briefing_enabled",
    "briefing_time",
    "timezone",
    "briefing_telegram_enabled",
    "awake_start",
    "awake_end",
    "work_start",
    "work_end",
    "work_days",
    "nicknames",
)


def _settings(user: dict[str, Any]) -> dict[str, Any]:
    return {field: user[field] for field in SETTINGS_FIELDS} | {
        "next_briefing_at": next_briefing_at(user, datetime.now(UTC))
    }


@router.get("/today", response_model=TodayBriefingRead, status_code=200)
async def read_todays_briefing(
    request: Request,
    response: Response,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict | Response:
    """`briefing` is null (not a 404) until today's briefing exists, so the screen can say when
    it will arrive (`next_briefing_at`). "Today" is the user's local date."""
    payload = {
        "briefing": await load_todays_briefing(db, current_user, datetime.now(UTC)),
        "briefing_enabled": current_user["briefing_enabled"],
        "next_briefing_at": next_briefing_at(current_user, datetime.now(UTC)),
    }
    return with_etag(request, response, payload, current_user["id"])


@router.get("/settings", response_model=BriefingSettingsRead, status_code=200)
async def read_briefing_settings(current_user: Annotated[dict, Depends(get_current_user)]) -> dict[str, Any]:
    return _settings(current_user)


@router.patch("/settings", response_model=BriefingSettingsRead, status_code=200)
async def patch_briefing_settings(
    body: BriefingSettingsUpdate,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any]:
    """The briefing goes out within 5 minutes after `briefing_time` (a local time in
    `timezone`). Changing `timezone` changes it for the whole account. The response is built
    from the user plus the changes, never from `update()`'s return value (the D-06 lesson)."""
    changes = body.model_dump(exclude_unset=True)
    if changes:
        await crud_users.update(db=db, object=changes, id=current_user["id"])
    return _settings({**current_user, **changes})
