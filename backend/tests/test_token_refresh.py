"""Unit tests for the dead-grant signal in `get_valid_access_token` (Feature Fc): a rejected
refresh (invalid_grant / 400 / 401) flags the row with `reconnect_required_at`; a successful one
clears it; a transient 5xx does neither. CRUD + the Google refresh call are mocked."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from uuid6 import uuid7

from src.app.core.integrations.token_refresh import get_valid_access_token

MODULE = "src.app.core.integrations.token_refresh"


def _stale_connection() -> dict:
    """A connection whose token is already expired, so a refresh is forced."""
    return {
        "id": uuid7(),
        "access_token": "enc-access",
        "refresh_token": "enc-refresh",
        "token_expires_at": datetime.now(UTC) - timedelta(hours=1),
    }


def _http_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://oauth2.googleapis.com/token")
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


@pytest.mark.asyncio
async def test_successful_refresh_clears_flag(mock_db):
    connection = _stale_connection()
    with (
        patch(f"{MODULE}.crud_integration_connections") as mock_crud,
        patch(f"{MODULE}.decrypt_token", side_effect=lambda t: t),
        patch(f"{MODULE}.encrypt_token", side_effect=lambda t: f"enc-{t}"),
        patch(
            f"{MODULE}.refresh_google_access_token",
            new=AsyncMock(return_value={"access_token": "fresh", "expires_in": 3600}),
        ),
    ):
        mock_crud.update = AsyncMock()
        token = await get_valid_access_token(mock_db, connection)

    assert token == "fresh"
    assert mock_crud.update.call_args.kwargs["object"]["reconnect_required_at"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 401])
async def test_dead_grant_sets_flag_and_reraises(mock_db, status_code):
    connection = _stale_connection()
    with (
        patch(f"{MODULE}.crud_integration_connections") as mock_crud,
        patch(f"{MODULE}.decrypt_token", side_effect=lambda t: t),
        patch(f"{MODULE}.refresh_google_access_token", new=AsyncMock(side_effect=_http_error(status_code))),
    ):
        mock_crud.update = AsyncMock()
        with pytest.raises(httpx.HTTPStatusError):
            await get_valid_access_token(mock_db, connection)

    update_obj = mock_crud.update.call_args.kwargs["object"]
    assert update_obj.keys() == {"reconnect_required_at"}
    assert update_obj["reconnect_required_at"] is not None


@pytest.mark.asyncio
async def test_transient_error_does_not_flag(mock_db):
    connection = _stale_connection()
    with (
        patch(f"{MODULE}.crud_integration_connections") as mock_crud,
        patch(f"{MODULE}.decrypt_token", side_effect=lambda t: t),
        patch(f"{MODULE}.refresh_google_access_token", new=AsyncMock(side_effect=_http_error(503))),
    ):
        mock_crud.update = AsyncMock()
        with pytest.raises(httpx.HTTPStatusError):
            await get_valid_access_token(mock_db, connection)

    mock_crud.update.assert_not_called()
