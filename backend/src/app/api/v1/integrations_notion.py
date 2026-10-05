"""Connect/callback/disconnect for the Notion OAuth integration — mirrors
`api/v1/integrations_google.py`'s shape closely, with the differences Notion's own
model forces:

- Notion issues one access token per connecting user (no combined multi-type grant like
  Google's Gmail+Calendar), so there's exactly one `NotionConnection` row per user, not
  two — no sibling-revocation dance needed on disconnect.
- No refresh token / expiry — Notion access tokens don't expire, so there's no
  `core/notion/token_refresh.py` equivalent; the stored token is used as-is until revoked.
- The callback is still a plain browser redirect (only `code`/`state` query params +
  cookies, no `Authorization` header) — the user is recovered from the existing httponly
  `refresh_token` cookie, exactly like Google's integrations callback.
"""

import uuid as uuid_pkg
from datetime import UTC, datetime
from typing import Annotated

import httpx
from fastapi import APIRouter, Cookie, Depends, Query, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.config import settings
from ...core.crypto import encrypt_token
from ...core.db.database import async_get_db
from ...core.exceptions.http_exceptions import NotFoundException
from ...core.integrations.return_path import (
    RETURN_TO_COOKIE,
    ReturnTo,
    callback_redirect,
    login_redirect,
    set_flow_cookies,
)
from ...core.logger import logging
from ...core.notion.client import search_accessible_pages
from ...core.notion.oauth import build_notion_authorize_url, exchange_code_for_tokens
from ...core.security import TokenType, verify_token
from ...crud.crud_notion_connection import crud_notion_connection
from ...crud.crud_notion_shared_page import crud_notion_shared_page
from ...schemas.integration_connection import AuthorizeUrlRead
from ...schemas.notion_connection import NotionConnectionCreateInternal, NotionConnectionRead
from ...schemas.notion_shared_page import NotionSharedPageCreateInternal
from ..dependencies import get_current_user

router = APIRouter(prefix="/integrations/notion", tags=["integrations"])
logger = logging.getLogger(__name__)

STATE_COOKIE = "notion_integrations_oauth_state"
# Scoped to this router so the callback deletes exactly what /connect set.
COOKIE_PATH = "/api/v1/integrations/notion"


@router.get("/connect", response_model=AuthorizeUrlRead, status_code=200)
async def connect_notion_integration(
    response: Response,
    current_user: Annotated[dict, Depends(get_current_user)],
    return_to: Annotated[ReturnTo, Query()] = "settings",
) -> dict[str, str]:
    state = str(uuid_pkg.uuid4())
    authorize_url = build_notion_authorize_url(state, redirect_uri=settings.NOTION_INTEGRATIONS_REDIRECT_URI)
    set_flow_cookies(response, state_cookie=STATE_COOKIE, state=state, return_to=return_to, path=COOKIE_PATH)
    return {"authorize_url": authorize_url}


@router.get("/callback")
async def notion_integrations_callback(
    db: Annotated[AsyncSession, Depends(async_get_db)],
    code: Annotated[str | None, Query()] = None,
    state: Annotated[str | None, Query()] = None,
    error: Annotated[str | None, Query()] = None,
    oauth_state: Annotated[str | None, Cookie(alias=STATE_COOKIE)] = None,
    return_to: Annotated[str | None, Cookie(alias=RETURN_TO_COOKIE)] = None,
    refresh_token_cookie: Annotated[str | None, Cookie(alias="refresh_token")] = None,
) -> RedirectResponse:
    """Every outcome redirects back to the frontend (see core/integrations/return_path.py).
    `error` is what Notion sends instead of `code` when the user presses Cancel."""

    def back_to_app(step: str, **params: str) -> RedirectResponse:
        return callback_redirect(return_to, state_cookie=STATE_COOKIE, path=COOKIE_PATH, step=step, params=params)

    if error:
        return back_to_app("notion", integration_error="denied", provider="notion")
    if not code or not oauth_state or oauth_state != state:
        return back_to_app("notion", integration_error="state", provider="notion")

    payload = await verify_token(refresh_token_cookie, TokenType.REFRESH, db) if refresh_token_cookie else None
    if not payload:
        return login_redirect(state_cookie=STATE_COOKIE, path=COOKIE_PATH)
    user_id = uuid_pkg.UUID(payload.sub)

    try:
        notion_tokens = await exchange_code_for_tokens(code, redirect_uri=settings.NOTION_INTEGRATIONS_REDIRECT_URI)
        notion_access_token: str = notion_tokens["access_token"]
        workspace_name: str | None = notion_tokens.get("workspace_name")

        await _upsert_connection(
            db=db,
            user_id=user_id,
            access_token=encrypt_token(notion_access_token),
            workspace_name=workspace_name,
            connected_at=datetime.now(UTC),
        )

        # Populate the initial shared-page grant list right away (the page picker just ran
        # as part of this OAuth flow) rather than waiting for the reconciliation cron's next
        # tick — see core/notion/resolution.py for the ongoing diff.
        await _sync_shared_pages(db, user_id, notion_access_token)
    except httpx.HTTPError:
        logger.exception(f"Notion integrations callback: token exchange or page sync failed for user {user_id}")
        return back_to_app("notion", integration_error="failed", provider="notion")

    return back_to_app("goals", connected="notion")


async def _upsert_connection(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    access_token: str,
    workspace_name: str | None,
    connected_at: datetime,
) -> None:
    existing = await crud_notion_connection.get(db=db, user_id=user_id)
    if existing:
        # A plain dict, not NotionConnectionUpdateInternal — every internal-only update
        # in this codebase goes through a dict (same convention as
        # integrations_google.py's _upsert_connection).
        await crud_notion_connection.update(
            db=db,
            object={
                "access_token": access_token,
                "workspace_name": workspace_name,
                "connected_at": connected_at,
                "revoked_at": None,
            },
            id=existing["id"],
        )
    else:
        await crud_notion_connection.create(
            db=db,
            object=NotionConnectionCreateInternal(
                user_id=user_id, access_token=access_token, workspace_name=workspace_name, connected_at=connected_at
            ),
            schema_to_select=NotionConnectionRead,
        )


async def _sync_shared_pages(db: AsyncSession, user_id: uuid_pkg.UUID, access_token: str) -> None:
    granted_at = datetime.now(UTC)
    pages = await search_accessible_pages(access_token)
    for page in pages:
        existing = await crud_notion_shared_page.get(db=db, user_id=user_id, notion_page_id=page["id"])
        if existing:
            if existing["revoked_at"] is not None:
                await crud_notion_shared_page.update(
                    db=db, object={"revoked_at": None, "granted_at": granted_at}, id=existing["id"]
                )
        else:
            await crud_notion_shared_page.create(
                db=db,
                object=NotionSharedPageCreateInternal(
                    user_id=user_id, notion_page_id=page["id"], granted_at=granted_at
                ),
            )


@router.delete("")
async def disconnect_notion_integration(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, str]:
    connection = await crud_notion_connection.get(db=db, user_id=current_user["id"])
    if not connection or connection["revoked_at"] is not None:
        raise NotFoundException("No connected Notion integration found.")

    await crud_notion_connection.update(db=db, object={"revoked_at": datetime.now(UTC)}, id=connection["id"])
    return {"status": "disconnected"}
