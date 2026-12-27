"""Answering a write confirmation (1.19). The web buttons and the Telegram tap both come through
`answer_confirmation`, so one answer wins and an unanswered question expires."""

import uuid as uuid_pkg
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_agent_runs import crud_agent_runs
from ...crud.crud_messages import crud_messages
from ...models.agent_run import AgentRun
from ...schemas.agent_run import AgentRunRead
from ...schemas.message import MessageChannel, MessageCreateInternal, MessageRead
from ..config import settings
from ..feed.resolution import resolve_message
from ..realtime.stream import publish_message
from ..utils import cache
from .chat import record_approval

EXPIRED_REPLY = "That request expired. Ask me again."
KEEP_OPTION_ID = "0"

AnswerOutcome = Literal["accepted", "expired", "already_answered", "invalid"]


async def answer_confirmation(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    run_id: uuid_pkg.UUID,
    *,
    option_id: str | None = None,
    option_ids: list[str] | None = None,
    channel: MessageChannel,
    queue: Any,
    chat_id: int | None = None,
) -> AnswerOutcome:
    """`option_id` answers a yes/no question, `option_ids` a pick-several one. `chat_id` is set for a
    Telegram tap, so the reply goes back there."""
    run = await crud_agent_runs.get(db=db, id=run_id, user_id=user_id, schema_to_select=AgentRunRead)
    if not run or run["status"] != "awaiting_confirmation":
        return "already_answered"
    found = await crud_messages.get_multi(
        db=db, user_id=user_id, agent_run_id=run_id, type="task_confirmation", limit=1,
        schema_to_select=MessageRead, return_total_count=False,
    )
    rows: Any = found["data"]
    message = rows[0] if rows else None  # none for a run paused before 1.19

    valid = {o["id"] for o in message["options"]} if message else {"y", "n", "a"}
    picks: list[str] | None = None
    if option_ids is not None:
        if not set(option_ids) <= valid:
            return "invalid"
        picks = [] if KEEP_OPTION_ID in option_ids else sorted(option_ids)
        decision = "y" if picks else "n"
    elif option_id in valid:
        decision = str(option_id)
    else:
        return "invalid"

    asked_at = (message or run)["created_at"]
    expired = datetime.now(UTC) - asked_at > timedelta(hours=settings.CONFIRMATION_TTL_HOURS)

    # One conditional UPDATE, so two taps (or both channels) can't both run the write.
    claimed = await db.execute(
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.status == "awaiting_confirmation")
        .values(status="done" if expired else "running")
        .returning(AgentRun.id)
    )
    if claimed.scalar_one_or_none() is None:
        await db.rollback()
        return "already_answered"
    if message:
        await resolve_message(
            db,
            message["id"],
            user_id,
            option_id=None if expired or picks is not None else decision,
            option_ids=None if expired else option_ids,
            text=None,
            channel=channel,
        )
    await db.commit()

    tool_name = run["state"]["remaining_calls"][0]["name"]
    outcome = "expired" if expired else {"y": "approved", "a": "always", "n": "refused"}[decision]
    await record_approval(db, user_id, run["conversation_id"], run_id, tool_name, outcome)
    if expired:
        await _post_expired(db, user_id, run["conversation_id"], channel, chat_id, queue)
        return "expired"
    await queue.enqueue_job("resume_agent_run", str(user_id), chat_id, str(run_id), decision, picks)
    return "accepted"


async def _post_expired(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    conversation_id: uuid_pkg.UUID,
    channel: MessageChannel,
    chat_id: int | None,
    queue: Any,
) -> None:
    published: Any = await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=user_id, conversation_id=conversation_id, role="assistant", type="text",
            channel=channel, content=EXPIRED_REPLY,
        ),
        schema_to_select=MessageRead,
    )
    if cache.client is not None:
        await publish_message(cache.client, user_id, published)
    if chat_id is not None:
        await queue.enqueue_job("send_telegram_message", chat_id, EXPIRED_REPLY, None)
