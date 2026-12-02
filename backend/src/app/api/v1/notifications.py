"""Notification delivery settings (Feature 1.13): the per-type Telegram toggle matrix + the computed
channel-health block the Settings screen (F1.7) and the integration badge (F1.8) render. In-app
delivery is always on, so it isn't a toggle. Mirrors api/v1/briefing.py's settings pattern.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.db.database import async_get_db
from ...core.notifications.health import telegram_channel_health
from ...crud.crud_telegram_link import crud_telegram_link
from ...crud.crud_users import crud_users
from ...schemas.notification import NotificationSettingsRead, NotificationSettingsUpdate
from ..dependencies import get_current_user

router = APIRouter(prefix="/notifications", tags=["notifications"])

# NotificationSettingsUpdate field -> the `users` column it writes.
_TELEGRAM_COLUMN = {"briefing": "briefing_telegram_enabled", "scouring": "scouring_telegram_enabled"}


async def _settings(db: AsyncSession, user: dict[str, Any]) -> dict[str, Any]:
    link = await crud_telegram_link.get(db=db, user_id=user["id"])
    return {
        "briefing": user["briefing_telegram_enabled"],
        "scouring": user["scouring_telegram_enabled"],
        "telegram_linked": link is not None,
        "telegram_health": telegram_channel_health(link) if link else None,
    }


@router.get("/settings", response_model=NotificationSettingsRead, status_code=200)
async def read_notification_settings(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any]:
    return await _settings(db, current_user)


@router.patch("/settings", response_model=NotificationSettingsRead, status_code=200)
async def patch_notification_settings(
    body: NotificationSettingsUpdate,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any]:
    """Flip the per-type Telegram toggles. The response is built from the user plus the changes,
    never from `update()`'s return value (the D-06 lesson), re-reading the link for live health."""
    changes = {_TELEGRAM_COLUMN[field]: value for field, value in body.model_dump(exclude_unset=True).items()}
    if changes:
        await crud_users.update(db=db, object=changes, id=current_user["id"])
    return await _settings(db, {**current_user, **changes})
