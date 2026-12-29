"""Password reset (issue 27), against an in-memory stand-in for Redis."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError

from src.app.api.v1 import password_reset as api
from src.app.core import password_reset as core
from src.app.core.config import EnvironmentOption, Settings
from src.app.core.exceptions.http_exceptions import BadRequestException, RateLimitException

EMAIL = "someone@example.com"


class _Redis:
    def __init__(self):
        self.data: dict = {}

    async def incr(self, key):
        self.data[key] = self.data.get(key, 0) + 1
        return self.data[key]

    async def expire(self, key, seconds):
        pass

    async def set(self, key, value, ex):
        self.data[key] = value

    async def getdel(self, key):
        return self.data.pop(key, None)


class _Session:
    async def __aenter__(self):
        return AsyncMock()

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def env():
    user = {"id": uuid4(), "email": EMAIL, "hashed_password": "old", "password_changed_at": None}
    users = SimpleNamespace(get=AsyncMock(return_value=user), update=AsyncMock())
    pool = SimpleNamespace(enqueue_job=AsyncMock())
    with (
        patch.object(core.cache, "client", _Redis()),
        patch.object(core, "crud_users", users),
        patch.object(api, "crud_users", users),
        patch.object(api.queue, "pool", pool),
        patch.object(core, "local_session", _Session),
        patch.object(core, "send_email", AsyncMock()) as send,
        patch.object(core.settings, "SMTP_HOST", "smtp.test"),
    ):
        yield SimpleNamespace(user=user, users=users, pool=pool, send=send)


async def _ask(env, email=EMAIL):
    return await api.request_password_reset(api.PasswordResetRequest(email=email), AsyncMock())


async def _mailed_token(env) -> str:
    await core.send_password_reset_email({}, str(env.user["id"]))
    return env.send.await_args.args[2].split("#token=")[1].split("\n")[0]


async def _set(token, password="newpass123"):
    body = api.PasswordResetConfirm(token=token, new_password=password)
    return await api.confirm_password_reset(body, AsyncMock())


@pytest.mark.asyncio
async def test_known_and_unknown_addresses_get_the_same_answer_and_one_job(env):
    known = await _ask(env)
    env.users.get.return_value = None
    unknown = await _ask(env, "nobody@example.com")
    assert known == unknown
    jobs = [call.args for call in env.pool.enqueue_job.await_args_list]
    assert jobs == [("send_password_reset_email", str(env.user["id"])), ("send_password_reset_email", "")]
    await core.send_password_reset_email({}, "")
    env.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_fourth_request_for_one_address_sends_nothing(env):
    answers = [await _ask(env) for _ in range(4)]
    assert len({a["status"] for a in answers}) == 1
    assert [c.args[1] for c in env.pool.enqueue_job.await_args_list][3] == ""


@pytest.mark.asyncio
async def test_a_link_sets_the_password_once_and_ends_sessions(env):
    token = await _mailed_token(env)
    await _set(token)
    saved = env.users.update.await_args.kwargs["object"]
    assert saved["password_changed_at"] and saved["hashed_password"] != "old"
    with pytest.raises(BadRequestException):
        await _set(token)


@pytest.mark.asyncio
async def test_unknown_and_outdated_links_are_refused(env):
    with pytest.raises(BadRequestException):
        await _set("not-a-token")
    token = await _mailed_token(env)
    env.user["password_changed_at"] = datetime.now(UTC) + timedelta(seconds=1)
    with pytest.raises(BadRequestException):
        await _set(token)
    env.users.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_too_many_tries_are_stopped(env):
    for _ in range(core.CONFIRMS_PER_MINUTE):
        with pytest.raises(BadRequestException):
            await _set("guess")
    with pytest.raises(RateLimitException):
        await _set("guess")


@pytest.mark.asyncio
async def test_a_google_account_is_told_to_use_google(env):
    env.user["hashed_password"] = None
    await core.send_password_reset_email({}, str(env.user["id"]))
    body = env.send.await_args.args[2]
    assert "Google" in body and "#token=" not in body


@pytest.mark.asyncio
async def test_the_logs_never_hold_the_address_or_the_token(env, caplog):
    token = await _mailed_token(env)
    env.send.side_effect = RuntimeError(f"refused {EMAIL}")
    await core.send_password_reset_email({}, str(env.user["id"]))
    assert str(env.user["id"]) in caplog.text
    assert EMAIL not in caplog.text and token not in caplog.text and "#token=" not in caplog.text


def test_production_needs_mail_settings():
    with pytest.raises(ValidationError, match="SMTP"):
        Settings(ENVIRONMENT=EnvironmentOption.PRODUCTION, SMTP_HOST="", _env_file=None)
