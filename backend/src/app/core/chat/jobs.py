"""ARQ job for the in-app chat channel (Feature Fb). `run_chat_reply` is the SSE twin of
`process_telegram_message`'s reply tail: the user turn was already persisted + published by
`POST /conversations/{id}/messages`, so this just runs the agent, persists the assistant turn, and
publishes it to the user's live stream. Delivery is SSE, not Telegram — same composition, a different
adapter (PRD §6.4).

Single-attempt (`max_tries=1` on the worker): a failed turn propagates uncaught rather than risk a
duplicate reply row / duplicate SSE push, exactly like `process_telegram_message` after its lock.
"""

import uuid as uuid_pkg
from typing import Any

from ...crud.crud_messages import crud_messages
from ...crud.crud_users import crud_users
from ...schemas.message import MessageCreateInternal, MessageRead
from ..db.database import local_session
from ..llm.approvals import answer_typed
from ..llm.chat import generate_chat_reply
from ..llm.conversation import ConversationReply
from ..llm.deadline import TIMEOUT_REPLY, TIMEOUTS, chat_deadline, log_timeout
from ..llm.service import BudgetExceededError
from ..logger import logging
from ..realtime.stream import publish_agent_step, publish_message
from ..utils import cache
from .deletion import conversation_exists

logger = logging.getLogger(__name__)

DAILY_LIMIT_REPLY = "You've reached today's AI usage limit. Please try again tomorrow."
FAILED_REPLY = "Sorry, I couldn't answer that just now — something went wrong on my side. Please try again in a moment."


async def _newest_interrupt(db: Any, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID) -> dict[str, Any] | None:
    """The interrupt message `generate_chat_reply` just stored for an `ask` suspension — it writes the
    row itself (so no plain-text copy here), so fetch the newest one to publish."""
    result = await crud_messages.get_multi(
        db=db,
        user_id=user_id,
        conversation_id=conversation_id,
        type__in=["interrupt", "task_confirmation"],
        sort_columns="seq",
        sort_orders="desc",
        limit=1,
        schema_to_select=MessageRead,
        return_total_count=False,
    )
    rows = result["data"]
    return rows[0] if rows else None  # type: ignore[index,return-value]


async def run_chat_reply(ctx: dict[str, Any], user_id: str, conversation_id: str) -> None:
    """Produce and deliver (over SSE) the assistant turn for an in-app chat message. Mirrors the
    reply tail of `process_telegram_message`: run `generate_chat_reply`, persist the assistant text
    (unless it's an `ask` interrupt, which stores its own typed message), and publish the stored row.
    The decision-log + budget metering ride inside `generate_chat_reply` (1.10.7 / 1.14), so no new
    logging here. A typed briefing answer in-app goes through `POST /feed/{id}/response`, not this job,
    so the briefing-pick branch of the Telegram path is deliberately absent (shortcut: in-app briefing
    answers are structured, not typed; add typed handling here if that changes)."""
    user_uuid = uuid_pkg.UUID(user_id)
    conversation_uuid = uuid_pkg.UUID(conversation_id)
    async with local_session() as db:
        user = await crud_users.get(db=db, id=user_uuid)
        if not user:
            logger.warning(f"Chat reply for unknown user {user_id}; dropping.")
            return
        if not await conversation_exists(db, conversation_uuid):
            return  # deleted while the job waited

        # Live action-trace: publish one ephemeral "thinking" step per tool the agent runs. Best-effort
        # (never persisted, never replayed), so it never affects the reply the user actually gets.
        step = 0

        async def on_step(tool_name: str) -> None:
            nonlocal step
            if cache.client is None:
                return
            step += 1
            await publish_agent_step(cache.client, user_uuid, conversation_uuid, tool_name, step)

        latest: Any = await crud_messages.get_multi(
            db=db, user_id=user_uuid, conversation_id=conversation_uuid, role="user", type="text",
            sort_columns="seq", sort_orders="desc", limit=1, schema_to_select=MessageRead, return_total_count=False,
        )
        if latest["data"] and await answer_typed(
            db, user_uuid, conversation_uuid, latest["data"][0]["content"], channel="in_app", queue=ctx["redis"]
        ):
            return  # the resumed run sends the reply

        try:
            async with chat_deadline():
                reply = await generate_chat_reply(db, user_uuid, conversation_uuid, on_step=on_step)
        except BudgetExceededError:
            logger.info(f"User {user_id} hit the daily token cap; sending the fixed limit reply.")
            reply = ConversationReply(text=DAILY_LIMIT_REPLY)
        except TIMEOUTS:
            logger.warning(f"Chat reply for user {user_id} took too long.")
            await db.rollback()
            await log_timeout(db, user_uuid, conversation_uuid)
            reply = ConversationReply(text=TIMEOUT_REPLY)
        except Exception:
            # Single-attempt job: without a reply the open chat waits on the thinking dots forever.
            # shortcut: an ARQ timeout cancels the job (CancelledError, not Exception), so it still hangs.
            logger.exception(f"Chat reply failed for user {user_id}; sending the fixed failure reply.")
            await db.rollback()
            reply = ConversationReply(text=FAILED_REPLY)

        if not await conversation_exists(db, conversation_uuid):
            return  # deleted while the reply was being written

        if reply.interrupt:
            # The question (ask or confirmation) is already stored by generate_chat_reply; publish that row.
            published = await _newest_interrupt(db, user_uuid, conversation_uuid)
        else:
            published = await crud_messages.create(
                db=db,
                object=MessageCreateInternal(
                    user_id=user_uuid,
                    conversation_id=conversation_uuid,
                    role="assistant",
                    type="text",
                    channel="in_app",
                    content=reply.text,
                ),
                schema_to_select=MessageRead,
            )

        if published is not None and cache.client is not None:
            await publish_message(cache.client, user_uuid, published)
