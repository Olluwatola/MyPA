"""`GET /integrations/status` — whether each integration is connected, for the onboarding
wizard (and later Settings). A connection counts as connected while its row exists with
`revoked_at IS NULL`; a Telegram link has no revoke column (unlinking deletes the row)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.db.database import async_get_db
from ...crud.crud_integration_connections import crud_integration_connections
from ...crud.crud_notion_connection import crud_notion_connection
from ...crud.crud_notion_shared_page import crud_notion_shared_page
from ...crud.crud_telegram_link import crud_telegram_link
from ...schemas.integration_status import IntegrationStatusRead
from ..dependencies import get_current_user

router = APIRouter(prefix="/integrations", tags=["integrations"])


@router.get("/status", response_model=IntegrationStatusRead, status_code=200)
async def read_integration_status(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any]:
    user_id = current_user["id"]

    google: dict[str, dict[str, Any]] = {}
    for integration_type in ("email", "calendar"):
        connection = await crud_integration_connections.get(
            db=db, user_id=user_id, type=integration_type, provider="google", revoked_at=None
        )
        google[integration_type] = (
            {
                "connected": True,
                "account": connection["external_account_identifier"],
                "connected_at": connection["connected_at"],
                # The query already filters revoked_at IS NULL, so a live row with a set
                # reconnect_required_at is a dead-token connection the user must re-grant.
                "needs_reconnect": connection["reconnect_required_at"] is not None,
            }
            if connection
            else {"connected": False}
        )

    link = await crud_telegram_link.get(db=db, user_id=user_id)

    notion = await crud_notion_connection.get(db=db, user_id=user_id, revoked_at=None)
    notion_status: dict[str, Any] = {"connected": False}
    if notion:
        notion_status = {
            "connected": True,
            "workspace_name": notion["workspace_name"],
            "shared_page_count": await crud_notion_shared_page.count(db=db, user_id=user_id, revoked_at=None),
            "connected_at": notion["connected_at"],
        }

    return {
        "email": google["email"],
        "calendar": google["calendar"],
        "telegram": {"connected": True, "linked_at": link["linked_at"]} if link else {"connected": False},
        "notion": notion_status,
    }
