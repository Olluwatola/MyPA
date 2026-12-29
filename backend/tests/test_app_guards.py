"""Startup guards and the one-off superuser script."""

from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from src.app.core.config import Settings
from src.app.main import app
from src.scripts.create_first_superuser import create_first_user


@pytest.mark.asyncio
async def test_superuser_script_creates_the_admin():
    session = AsyncMock()
    session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=None))
    session.add = Mock()
    await create_first_user(session)
    assert session.add.call_args.args[0].is_superuser is True


def test_another_origin_gets_no_cors_permission():
    response = TestClient(app).options(
        "/api/v1/health", headers={"Origin": "https://evil.test", "Access-Control-Request-Method": "GET"}
    )
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_wildcard_cors_refuses_to_start_when_deployed(environment):
    with pytest.raises(ValueError, match="CORS_ORIGINS"):
        mail = {"SMTP_HOST": "h", "SMTP_USER": "u", "SMTP_PASSWORD": "p", "SMTP_FROM": "f"}
        Settings(ENVIRONMENT=environment, CORS_ORIGINS=["*"], **mail)
