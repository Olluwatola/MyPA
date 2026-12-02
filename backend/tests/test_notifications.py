"""Unit tests for Feature 1.13 notifications: the unified per-type Telegram preference read
(core/notifications/preferences.py), the computed channel health (core/notifications/health.py),
and the /notifications/settings endpoint (api/v1/notifications.py)."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from src.app.api.v1.notifications import patch_notification_settings, read_notification_settings
from src.app.core.notifications.health import telegram_channel_health
from src.app.core.notifications.preferences import telegram_type_enabled
from src.app.schemas.notification import NotificationSettingsUpdate

MODULE = "src.app.api.v1.notifications"


@pytest.fixture
def notif_user(current_user_dict):
    return current_user_dict | {"briefing_telegram_enabled": True, "scouring_telegram_enabled": True}


class TestTelegramTypeEnabled:
    def test_each_type_maps_to_its_column(self, notif_user):
        assert telegram_type_enabled(notif_user, "briefing") is True
        assert telegram_type_enabled(notif_user, "scouring") is True

    def test_a_disabled_type_is_false(self, notif_user):
        assert telegram_type_enabled(notif_user | {"scouring_telegram_enabled": False}, "scouring") is False


class TestTelegramChannelHealth:
    def test_zero_failures_is_healthy(self):
        health = telegram_channel_health({"consecutive_failure_count": 0, "last_failure_at": None})
        assert health == {"healthy": True, "consecutive_failures": 0, "last_failure_at": None}

    def test_at_the_threshold_is_unhealthy_with_the_timestamp(self):
        failed_at = datetime.now(UTC)
        health = telegram_channel_health({"consecutive_failure_count": 3, "last_failure_at": failed_at})
        assert health["healthy"] is False
        assert health["consecutive_failures"] == 3
        assert health["last_failure_at"] == failed_at


class TestReadNotificationSettings:
    @pytest.mark.asyncio
    async def test_returns_the_matrix_with_health_when_linked(self, mock_db, notif_user):
        with patch(f"{MODULE}.crud_telegram_link") as crud_link:
            crud_link.get = AsyncMock(return_value={"consecutive_failure_count": 0, "last_failure_at": None})
            out = await read_notification_settings(notif_user, mock_db)
        assert out["briefing"] is True and out["scouring"] is True
        assert out["telegram_linked"] is True
        assert out["telegram_health"]["healthy"] is True

    @pytest.mark.asyncio
    async def test_no_link_means_not_linked_and_no_health(self, mock_db, notif_user):
        with patch(f"{MODULE}.crud_telegram_link") as crud_link:
            crud_link.get = AsyncMock(return_value=None)
            out = await read_notification_settings(notif_user, mock_db)
        assert out["telegram_linked"] is False
        assert out["telegram_health"] is None


class TestPatchNotificationSettings:
    @pytest.mark.asyncio
    async def test_flips_a_toggle_and_writes_its_column(self, mock_db, notif_user):
        with patch(f"{MODULE}.crud_telegram_link") as crud_link, patch(f"{MODULE}.crud_users") as crud_users_mock:
            crud_link.get = AsyncMock(return_value=None)
            crud_users_mock.update = AsyncMock()
            out = await patch_notification_settings(NotificationSettingsUpdate(scouring=False), notif_user, mock_db)
        assert crud_users_mock.update.call_args.kwargs["object"] == {"scouring_telegram_enabled": False}
        assert out["scouring"] is False and out["briefing"] is True

    @pytest.mark.asyncio
    async def test_no_changes_skips_the_write(self, mock_db, notif_user):
        with patch(f"{MODULE}.crud_telegram_link") as crud_link, patch(f"{MODULE}.crud_users") as crud_users_mock:
            crud_link.get = AsyncMock(return_value=None)
            crud_users_mock.update = AsyncMock()
            await patch_notification_settings(NotificationSettingsUpdate(), notif_user, mock_db)
        crud_users_mock.update.assert_not_called()

    def test_unknown_type_is_rejected(self):
        with pytest.raises(ValidationError):
            NotificationSettingsUpdate(interrupts=True)  # type: ignore[call-arg]

    def test_explicit_null_is_rejected(self):
        with pytest.raises(ValidationError):
            NotificationSettingsUpdate(briefing=None)
