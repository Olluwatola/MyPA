"""Unit tests for api/v1/briefing.py — today's briefing, and the settings routes behind
required proof (f) (the briefing on/off and send-to-Telegram switches), plus time-zone
validation on register."""

from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Request, Response
from pydantic import ValidationError
from uuid6 import uuid7

from src.app.api.v1.briefing import patch_briefing_settings, read_briefing_settings, read_todays_briefing
from src.app.schemas.briefing import BriefingSettingsUpdate
from src.app.schemas.user import UserCreate

MODULE = "src.app.api.v1.briefing"


def _request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/api/v1/briefing/today", "headers": []})


@pytest.fixture
def briefing_user(current_user_dict):
    return current_user_dict | {
        "timezone": "Africa/Lagos",
        "briefing_enabled": True,
        "briefing_time": time(7, 0),
        "briefing_telegram_enabled": True,
        "last_briefing_sent_at": None,
        "awake_start": time(7),
        "awake_end": time(22),
        "work_start": time(9),
        "work_end": time(17),
        "work_days": [0, 1, 2, 3, 4],
        "nicknames": "",
    }


class TestReadTodaysBriefing:
    @pytest.mark.asyncio
    async def test_none_yet_is_null_with_next_time(self, mock_db, briefing_user):
        with patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=None)):
            payload = await read_todays_briefing(_request(), Response(), briefing_user, mock_db)
        assert payload["briefing"] is None
        assert payload["briefing_enabled"] is True
        assert payload["next_briefing_at"] is not None

    @pytest.mark.asyncio
    async def test_returns_todays_briefing(self, mock_db, briefing_user):
        row = {"id": uuid7(), "type": "briefing"}
        with patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=row)):
            payload = await read_todays_briefing(_request(), Response(), briefing_user, mock_db)
        assert payload["briefing"] == row


class TestReadBriefingSettings:
    @pytest.mark.asyncio
    async def test_values_from_the_user(self, briefing_user):
        settings = await read_briefing_settings(briefing_user)
        assert settings["briefing_time"] == time(7, 0)
        assert settings["timezone"] == "Africa/Lagos"
        assert settings["briefing_telegram_enabled"] is True
        # Never sent: today's 07:00 Lagos if still ahead, otherwise "now" (the catch-up is due).
        next_at = settings["next_briefing_at"]
        now = datetime.now(UTC)
        assert next_at.tzinfo is not None
        assert now - timedelta(minutes=1) <= next_at <= now + timedelta(days=1)


class TestPatchBriefingSettings:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "change",
        [
            {"briefing_time": time(6, 30)},
            {"timezone": "Europe/London"},
            {"briefing_telegram_enabled": False},
            {"briefing_enabled": False},
        ],
    )
    async def test_each_field_alone(self, mock_db, briefing_user, change):
        with patch(f"{MODULE}.crud_users") as mock_crud:
            mock_crud.update = AsyncMock()
            result = await patch_briefing_settings(BriefingSettingsUpdate(**change), briefing_user, mock_db)
        mock_crud.update.assert_awaited_once_with(db=mock_db, object=change, id=briefing_user["id"])
        for field, value in change.items():
            assert result[field] == value

    @pytest.mark.asyncio
    async def test_turning_it_off_clears_next_briefing(self, mock_db, briefing_user):
        """(f)"""
        with patch(f"{MODULE}.crud_users") as mock_crud:
            mock_crud.update = AsyncMock()
            result = await patch_briefing_settings(
                BriefingSettingsUpdate(briefing_enabled=False), briefing_user, mock_db
            )
        assert result["briefing_enabled"] is False
        assert result["next_briefing_at"] is None

    @pytest.mark.asyncio
    async def test_empty_body_changes_nothing(self, mock_db, briefing_user):
        with patch(f"{MODULE}.crud_users") as mock_crud:
            mock_crud.update = AsyncMock()
            await patch_briefing_settings(BriefingSettingsUpdate(), briefing_user, mock_db)
        mock_crud.update.assert_not_called()

    @pytest.mark.parametrize("zone", ["Mars/Base", "utc", "", "../etc"])
    def test_bad_time_zone_is_rejected(self, zone):
        with pytest.raises(ValidationError):
            BriefingSettingsUpdate(timezone=zone)

    @pytest.mark.parametrize("field", ["briefing_enabled", "briefing_time", "timezone", "briefing_telegram_enabled"])
    def test_explicit_null_is_rejected(self, field):
        with pytest.raises(ValidationError):
            BriefingSettingsUpdate(**{field: None})

    def test_seconds_are_dropped(self):
        assert BriefingSettingsUpdate(briefing_time="07:30:45").briefing_time == time(7, 30)

    def test_unknown_field_is_rejected(self):
        with pytest.raises(ValidationError):
            BriefingSettingsUpdate(last_briefing_sent_at=datetime.now(UTC))  # type: ignore[call-arg]


class TestRegisterTimeZone:
    def test_bad_zone_rejected_on_register(self, sample_user_data):
        with pytest.raises(ValidationError):
            UserCreate(**sample_user_data, timezone="Not/AZone")

    def test_default_and_real_zone(self, sample_user_data):
        assert UserCreate(**sample_user_data).timezone == "UTC"
        assert UserCreate(**sample_user_data, timezone="Africa/Lagos").timezone == "Africa/Lagos"
