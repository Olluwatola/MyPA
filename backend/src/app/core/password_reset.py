"""Password reset (issue 27): one-use, 30-minute links. Logs and job arguments carry the user id only."""

import hashlib
import json
import secrets
import uuid as uuid_pkg
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ..crud.crud_users import crud_users
from .config import EnvironmentOption, settings
from .db.database import local_session
from .email import send_email
from .logger import logging
from .utils import cache

logger = logging.getLogger(__name__)

TOKEN_SECONDS = 30 * 60
REQUESTS_PER_EMAIL_PER_HOUR = 3
REQUESTS_PER_HOUR = 100
CONFIRMS_PER_MINUTE = 20


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def _over(key: str, limit: int, seconds: int) -> bool:
    """Fixed-window counter, as in telegram/rate_limit.py."""
    assert cache.client is not None, "Redis cache client not initialized."
    count = await cache.client.incr(f"pwreset_limit:{key}")
    if count == 1:
        await cache.client.expire(f"pwreset_limit:{key}", seconds)
    return count > limit


async def request_is_limited(email: str) -> bool:
    # The per-address count comes first, so one address can't use up everyone's hourly total.
    if await _over(f"email:{_digest(email.lower())}", REQUESTS_PER_EMAIL_PER_HOUR, 3600):
        return True
    return await _over("requests", REQUESTS_PER_HOUR, 3600)


async def confirm_is_limited() -> bool:
    return await _over("confirms", CONFIRMS_PER_MINUTE, 60)


async def redeem_token(db: AsyncSession, token: str) -> dict[str, Any] | None:
    """The account a link is for, using the link up. `None` if unknown, used, expired or outdated."""
    assert cache.client is not None, "Redis cache client not initialized."
    stored = await cache.client.getdel(f"pwreset:{_digest(token)}")
    if stored is None:
        return None
    user_id, issued = json.loads(stored)
    user = await crud_users.get(db=db, id=uuid_pkg.UUID(user_id))
    changed_at = user.get("password_changed_at") if user else None
    if not user or (changed_at is not None and issued < changed_at.timestamp()):
        return None
    return user


async def send_password_reset_email(ctx: dict[str, Any], user_id: str) -> None:
    """ARQ job. `user_id` is empty for an unknown address or a limited request: nothing to send."""
    if not user_id:
        return
    async with local_session() as db:
        user = await crud_users.get(db=db, id=uuid_pkg.UUID(user_id))
    if not user:
        return

    token = None
    if user["hashed_password"]:
        assert cache.client is not None, "Redis cache client not initialized."
        token = secrets.token_urlsafe(32)
        value = json.dumps([user_id, datetime.now(UTC).timestamp()])
        await cache.client.set(f"pwreset:{_digest(token)}", value, ex=TOKEN_SECONDS)
        link = f"{settings.FRONTEND_URL}/reset-password#token={token}"
        body = (
            f"Set a new password for MyPA:\n\n{link}\n\n"
            "The link works once, for 30 minutes. If you didn't ask for this, ignore this email."
        )
    else:
        link = f"{settings.FRONTEND_URL}/login"
        body = (
            "Your MyPA account signs in with Google, so it has no password to reset.\n\n"
            f"Choose “Continue with Google” here:\n\n{link}"
        )

    if not settings.SMTP_HOST:
        if settings.ENVIRONMENT == EnvironmentOption.LOCAL:
            logger.warning(f"SMTP is not set up; the link for user {user_id} is: {link}")
        else:
            logger.error(f"SMTP is not set up; no password email for user {user_id}.")
        return
    try:
        await send_email(user["email"], "Your MyPA password", body)
    except Exception as exc:
        # The type only: mail errors can quote the address.
        logger.error(f"Password email for user {user_id} failed: {type(exc).__name__}")
        return
    logger.info(f"Password email sent for user {user_id}.")
