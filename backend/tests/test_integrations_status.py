"""Unit tests for `GET /integrations/status` — the CRUD layer is mocked, same convention
as test_integrations_google.py."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.api.v1.integrations_status import read_integration_status
from src.app.schemas.integration_status import IntegrationStatusRead

MODULE = "src.app.api.v1.integrations_status"


class TestReadIntegrationStatus:
    @pytest.mark.asyncio
    async def test_nothing_connected(self, mock_db, current_user_dict):
        with (
            patch(f"{MODULE}.crud_integration_connections") as mock_google_crud,
            patch(f"{MODULE}.crud_telegram_link") as mock_telegram_crud,
            patch(f"{MODULE}.crud_notion_connection") as mock_notion_crud,
            patch(f"{MODULE}.crud_notion_shared_page") as mock_pages_crud,
        ):
            mock_google_crud.get = AsyncMock(return_value=None)
            mock_telegram_crud.get = AsyncMock(return_value=None)
            mock_notion_crud.get = AsyncMock(return_value=None)
            mock_pages_crud.count = AsyncMock()

            result = await read_integration_status(current_user=current_user_dict, db=mock_db)

        status = IntegrationStatusRead.model_validate(result)
        assert not status.email.connected
        assert not status.calendar.connected
        assert not status.telegram.connected
        assert not status.notion.connected
        assert status.notion.shared_page_count == 0
        mock_pages_crud.count.assert_not_called()

    @pytest.mark.asyncio
    async def test_everything_connected(self, mock_db, current_user_dict):
        connected_at = datetime.now(UTC)
        google_row = {
            "external_account_identifier": "ada@example.com",
            "connected_at": connected_at,
            "reconnect_required_at": None,
        }

        with (
            patch(f"{MODULE}.crud_integration_connections") as mock_google_crud,
            patch(f"{MODULE}.crud_telegram_link") as mock_telegram_crud,
            patch(f"{MODULE}.crud_notion_connection") as mock_notion_crud,
            patch(f"{MODULE}.crud_notion_shared_page") as mock_pages_crud,
        ):
            mock_google_crud.get = AsyncMock(return_value=google_row)
            mock_telegram_crud.get = AsyncMock(return_value={"id": uuid7(), "linked_at": connected_at})
            mock_notion_crud.get = AsyncMock(return_value={"workspace_name": "Ada's", "connected_at": connected_at})
            mock_pages_crud.count = AsyncMock(return_value=7)

            result = await read_integration_status(current_user=current_user_dict, db=mock_db)

        status = IntegrationStatusRead.model_validate(result)
        assert status.email.connected and status.email.account == "ada@example.com"
        assert not status.email.needs_reconnect and not status.notion.needs_reconnect
        assert status.calendar.connected
        assert status.telegram.connected and status.telegram.linked_at == connected_at
        assert status.notion.connected
        assert status.notion.workspace_name == "Ada's"
        assert status.notion.shared_page_count == 7

        # Revoked rows don't count as connected.
        for call in mock_google_crud.get.call_args_list:
            assert call.kwargs["revoked_at"] is None
        assert mock_notion_crud.get.call_args.kwargs["revoked_at"] is None
        assert mock_pages_crud.count.call_args.kwargs == {
            "db": mock_db,
            "user_id": current_user_dict["id"],
            "revoked_at": None,
        }

    @pytest.mark.asyncio
    async def test_dead_token_shows_needs_reconnect(self, mock_db, current_user_dict):
        """A live (non-revoked) row with reconnect_required_at set is connected-but-unhealthy."""
        google_row = {
            "external_account_identifier": "ada@example.com",
            "connected_at": datetime.now(UTC),
            "reconnect_required_at": datetime.now(UTC),
        }
        with (
            patch(f"{MODULE}.crud_integration_connections") as mock_google_crud,
            patch(f"{MODULE}.crud_telegram_link") as mock_telegram_crud,
            patch(f"{MODULE}.crud_notion_connection") as mock_notion_crud,
            patch(f"{MODULE}.crud_notion_shared_page") as mock_pages_crud,
        ):
            mock_google_crud.get = AsyncMock(return_value=google_row)
            mock_telegram_crud.get = AsyncMock(return_value=None)
            mock_notion_crud.get = AsyncMock(return_value=None)
            mock_pages_crud.count = AsyncMock()

            result = await read_integration_status(current_user=current_user_dict, db=mock_db)

        status = IntegrationStatusRead.model_validate(result)
        assert status.email.connected and status.email.needs_reconnect
        assert status.calendar.connected and status.calendar.needs_reconnect
