"""How long a chat reply may wait (issue 28). Each model call a reply makes gets the short limit; background
work keeps the long one. The whole reply is stopped just before the job limit, so the user still hears back."""

import asyncio
import uuid as uuid_pkg
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ..chat.deletion import conversation_exists
from ..config import settings

TIMEOUT_REPLY = "Sorry, that took too long. If you asked me to change something, check before asking again."
TIMEOUTS = (TimeoutError, httpx.TimeoutException)

_answering: ContextVar[bool] = ContextVar("answering_the_user", default=False)


def call_timeout_seconds() -> float:
    """The limit for one attempt at a model call made right now."""
    return settings.LLM_CHAT_TIMEOUT_SECONDS if _answering.get() else settings.LLM_TIMEOUT_SECONDS


@asynccontextmanager
async def chat_deadline() -> AsyncGenerator[None, None]:
    """Wraps the work of answering the user."""
    token = _answering.set(True)
    try:
        async with asyncio.timeout(settings.CHAT_REPLY_DEADLINE_SECONDS):
            yield
    finally:
        _answering.reset(token)


async def log_timeout(db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID) -> None:
    """One decision-log row for a reply that was given up on: ids only."""
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id,
            conversation_id=conversation_id if await conversation_exists(db, conversation_id) else None,
            prompt_version="chat-timeout",
            steps=0,
            verified=False,
            tools=[{"engine": "model_call", "ok": False, "error": "timeout"}],
        ),
    )
