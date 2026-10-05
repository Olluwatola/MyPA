"""Unit tests for the Notion OAuth connect/callback/disconnect flow — mirrors
test_integrations_google.py's shape: state-cookie CSRF, refresh_token-cookie user
recovery, upsert-not-duplicate, disconnect."""

from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import Response
from uuid6 import uuid7

from src.app.api.v1.integrations_notion import (
    STATE_COOKIE,
    connect_notion_integration,
    disconnect_notion_integration,
    notion_integrations_callback,
)
from src.app.core.config import settings
from src.app.core.exceptions.http_exceptions import NotFoundException

MODULE = "src.app.api.v1.integrations_notion"


def _location(response) -> tuple[str, dict[str, list[str]]]:
    parsed = urlparse(response.headers["location"])
    return parsed.path, parse_qs(parsed.query)


class TestConnect:
    @pytest.mark.asyncio
    async def test_returns_authorize_url_and_sets_both_cookies(self, current_user_dict):
        response = Response()
        result = await connect_notion_integration(
            response=response, current_user=current_user_dict, return_to="onboarding"
        )

        assert "authorize_url" in result
        cookies = [value.decode() for key, value in response.raw_headers if key == b"set-cookie"]
        assert any(c.startswith(f"{STATE_COOKIE}=") for c in cookies)
        assert any(c.startswith("integrations_return_to=onboarding") for c in cookies)
        assert all("Path=/api/v1/integrations/notion" in c for c in cookies)


class TestCallback:
    @pytest.mark.asyncio
    async def test_denied_redirects_back_to_the_notion_step(self, mock_db):
        response = await notion_integrations_callback(db=mock_db, error="access_denied", return_to="onboarding")

        path, query = _location(response)
        assert path == "/onboarding"
        assert query == {"step": ["notion"], "integration_error": ["denied"], "provider": ["notion"]}

    @pytest.mark.asyncio
    async def test_missing_state_cookie_redirects_with_state_error(self, mock_db):
        response = await notion_integrations_callback(
            db=mock_db, code="abc", state="xyz", oauth_state=None, return_to="onboarding"
        )

        _, query = _location(response)
        assert query["integration_error"] == ["state"]

    @pytest.mark.asyncio
    async def test_mismatched_state_redirects_with_state_error(self, mock_db):
        response = await notion_integrations_callback(
            db=mock_db, code="abc", state="xyz", oauth_state="different", return_to="onboarding"
        )

        _, query = _location(response)
        assert query["integration_error"] == ["state"]

    @pytest.mark.asyncio
    async def test_missing_refresh_token_cookie_redirects_to_login(self, mock_db):
        response = await notion_integrations_callback(
            db=mock_db, code="abc", state="xyz", oauth_state="xyz", refresh_token_cookie=None
        )

        assert response.headers["location"] == f"{settings.FRONTEND_URL}/login"

    @pytest.mark.asyncio
    async def test_provider_failure_redirects_with_failed_error(self, mock_db):
        token_payload = type("Payload", (), {"sub": str(uuid7())})()

        with (
            patch(f"{MODULE}.verify_token", new=AsyncMock(return_value=token_payload)),
            patch(f"{MODULE}.exchange_code_for_tokens", new=AsyncMock(side_effect=httpx.ConnectError("down"))),
        ):
            response = await notion_integrations_callback(
                db=mock_db,
                code="abc",
                state="xyz",
                oauth_state="xyz",
                return_to="onboarding",
                refresh_token_cookie="rt",
            )

        path, query = _location(response)
        assert path == "/onboarding"
        assert query["step"] == ["notion"]
        assert query["integration_error"] == ["failed"]

    @pytest.mark.asyncio
    async def test_valid_callback_upserts_connection_and_syncs_pages(self, mock_db):
        user_id = uuid7()
        token_payload = type("Payload", (), {"sub": str(user_id)})()

        with (
            patch(f"{MODULE}.verify_token", new=AsyncMock(return_value=token_payload)),
            patch(
                f"{MODULE}.exchange_code_for_tokens",
                new=AsyncMock(return_value={"access_token": "notion-token", "workspace_name": "Acme"}),
            ),
            patch(f"{MODULE}.encrypt_token", return_value="encrypted"),
            patch(f"{MODULE}.crud_notion_connection") as mock_conn_crud,
            patch(f"{MODULE}.search_accessible_pages", new=AsyncMock(return_value=[])),
        ):
            mock_conn_crud.get = AsyncMock(return_value=None)
            mock_conn_crud.create = AsyncMock()

            response = await notion_integrations_callback(
                db=mock_db,
                code="abc",
                state="xyz",
                oauth_state="xyz",
                return_to="onboarding",
                refresh_token_cookie="rt",
            )

        assert response.status_code == 307
        path, query = _location(response)
        assert path == "/onboarding"
        assert query == {"step": ["goals"], "connected": ["notion"]}
        mock_conn_crud.create.assert_called_once()

    @pytest.mark.asyncio
    async def test_reconnect_upserts_existing_row_not_a_duplicate(self, mock_db):
        user_id = uuid7()
        token_payload = type("Payload", (), {"sub": str(user_id)})()
        existing = {"id": uuid7()}

        with (
            patch(f"{MODULE}.verify_token", new=AsyncMock(return_value=token_payload)),
            patch(
                f"{MODULE}.exchange_code_for_tokens",
                new=AsyncMock(return_value={"access_token": "notion-token", "workspace_name": "Acme"}),
            ),
            patch(f"{MODULE}.encrypt_token", return_value="encrypted"),
            patch(f"{MODULE}.crud_notion_connection") as mock_conn_crud,
            patch(f"{MODULE}.search_accessible_pages", new=AsyncMock(return_value=[])),
        ):
            mock_conn_crud.get = AsyncMock(return_value=existing)
            mock_conn_crud.update = AsyncMock()
            mock_conn_crud.create = AsyncMock()

            await notion_integrations_callback(
                db=mock_db, code="abc", state="xyz", oauth_state="xyz", refresh_token_cookie="rt"
            )

        mock_conn_crud.update.assert_called_once()
        mock_conn_crud.create.assert_not_called()


class TestDisconnect:
    @pytest.mark.asyncio
    async def test_no_connection_raises_not_found(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_notion_connection") as mock_conn_crud:
            mock_conn_crud.get = AsyncMock(return_value=None)
            with pytest.raises(NotFoundException):
                await disconnect_notion_integration(current_user=current_user_dict, db=mock_db)

    @pytest.mark.asyncio
    async def test_revokes_the_connection(self, mock_db, current_user_dict):
        connection = {"id": uuid7(), "revoked_at": None}
        with patch(f"{MODULE}.crud_notion_connection") as mock_conn_crud:
            mock_conn_crud.get = AsyncMock(return_value=connection)
            mock_conn_crud.update = AsyncMock()

            result = await disconnect_notion_integration(current_user=current_user_dict, db=mock_db)

        assert result == {"status": "disconnected"}
        mock_conn_crud.update.assert_called_once()
