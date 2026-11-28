"""Telegram conversation navigation (Feature 1.10.5, B-13): `/chats` to browse conversations,
tap one to open it (and make it the active head so replies land there), `/reset` to go back.

Telegram is one flat timeline, so "which conversation" is MyPA state (telegram_link's head), not
a Telegram thread. Pages are sent as new messages (no edit-in-place — the simplest thing that
works), 20 per page (decided 2026-11-19, tunable)."""

import uuid as uuid_pkg
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...crud.crud_telegram_link import crud_telegram_link
from ...schemas.conversation import ConversationRead
from ...schemas.message import MessageRead
from ..chat.routing import on_conversation_selected, on_reset
from ..config import settings
from ..db.database import local_session
from .client import build_inline_keyboard, telegram_answer_callback_query

NAV_PAGE_SIZE = settings.TELEGRAM_NAV_PAGE_SIZE  # env TELEGRAM_NAV_PAGE_SIZE, default 20 (B-13)
NAV_PREFIX = "chats:"
RESET_MESSAGE = "Back to your active chat."
NO_CONVERSATIONS_MESSAGE = "No conversations yet — say hello and I'll start one."
CONVERSATION_GONE_MESSAGE = "That conversation is no longer available."
_ROLE_LABEL = {"user": "You", "assistant": "MyPA"}


async def render_chats_page(db: AsyncSession, user_id: uuid_pkg.UUID, page: int) -> tuple[str, dict[str, Any] | None]:
    """One page of the user's conversations, newest-active first, as a tappable list with ◀ ▶."""
    result = await crud_conversations.get_multi(
        db=db,
        user_id=user_id,
        sort_columns="last_activity_at",
        sort_orders="desc",
        offset=page * NAV_PAGE_SIZE,
        limit=NAV_PAGE_SIZE + 1,  # one extra to know whether a next page exists
        schema_to_select=ConversationRead,
        return_total_count=False,
    )
    rows: list[dict[str, Any]] = result["data"]  # type: ignore[assignment]
    has_more = len(rows) > NAV_PAGE_SIZE
    rows = rows[:NAV_PAGE_SIZE]
    if not rows and page == 0:
        return NO_CONVERSATIONS_MESSAGE, None

    buttons: list[list[tuple[str, str]]] = [[(row["title"], f"{NAV_PREFIX}open:{row['id']}")] for row in rows]
    nav: list[tuple[str, str]] = []
    if page > 0:
        nav.append(("◀", f"{NAV_PREFIX}page:{page - 1}"))
    if has_more:
        nav.append(("▶", f"{NAV_PREFIX}page:{page + 1}"))
    if nav:
        buttons.append(nav)
    return "Your conversations:", build_inline_keyboard(buttons)


async def render_conversation(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID, before_seq: int | None = None
) -> tuple[str, dict[str, Any] | None]:
    """The conversation's last `NAV_PAGE_SIZE` turns (oldest-first for reading), with an "Older"
    button when there are more. Ownership-checked."""
    conversation = await crud_conversations.get(
        db=db, id=conversation_id, user_id=user_id, schema_to_select=ConversationRead
    )
    if not conversation:
        return CONVERSATION_GONE_MESSAGE, None

    filters: dict[str, Any] = {"conversation_id": conversation_id, "user_id": user_id}
    if before_seq is not None:
        filters["seq__lt"] = before_seq
    result = await crud_messages.get_multi(
        db=db,
        sort_columns="seq",
        sort_orders="desc",
        limit=NAV_PAGE_SIZE + 1,
        schema_to_select=MessageRead,
        return_total_count=False,
        **filters,
    )
    rows: list[dict[str, Any]] = result["data"]  # type: ignore[assignment]
    has_more = len(rows) > NAV_PAGE_SIZE
    rows = list(reversed(rows[:NAV_PAGE_SIZE]))

    lines = [conversation["title"]]
    lines += [f"{_ROLE_LABEL.get(r['role'], r['role'])}: {r['content']}" for r in rows] or ["(no messages yet)"]
    keyboard = None
    if has_more and rows:
        keyboard = build_inline_keyboard([[("⬆️ Older", f"{NAV_PREFIX}open:{conversation_id}:{rows[0]['seq']}")]])
    return "\n".join(lines), keyboard


async def process_telegram_command(ctx: dict[str, Any], user_id: str, chat_id: int, text: str) -> None:
    """`/chats` and `/reset` — dispatched here from the webhook. Not conversation turns: no
    processing lock, no extraction, no reply pipeline."""
    async with local_session() as db:
        if text == "/reset":
            link = await crud_telegram_link.get(db=db, telegram_chat_id=chat_id)
            if link:
                await on_reset(db, link["id"])
                await db.commit()
            await ctx["redis"].enqueue_job("send_telegram_message", chat_id, RESET_MESSAGE)
            return
        message, keyboard = await render_chats_page(db, uuid_pkg.UUID(user_id), 0)
    await ctx["redis"].enqueue_job("send_telegram_message", chat_id, message, keyboard)


async def handle_nav_callback(
    ctx: dict[str, Any], user_id: str, chat_id: int, callback_query_id: str, data: str
) -> None:
    """A tap on a `/chats` button: page nav (`chats:page:<n>`) or open a conversation
    (`chats:open:<id>[:<before_seq>]`). Answered first (clears the spinner); selecting (not paging
    older) sets the active head. Unparseable data is a no-op."""
    await telegram_answer_callback_query(callback_query_id)
    parts = data.split(":")  # chats : page|open : ...
    try:
        async with local_session() as db:
            user_uuid = uuid_pkg.UUID(user_id)
            if parts[1] == "page":
                message, keyboard = await render_chats_page(db, user_uuid, int(parts[2]))
            else:
                conversation_id = uuid_pkg.UUID(parts[2])
                before_seq = int(parts[3]) if len(parts) > 3 else None
                if before_seq is None:
                    link = await crud_telegram_link.get(db=db, telegram_chat_id=chat_id)
                    if link:
                        await on_conversation_selected(db, link["id"], conversation_id)
                        await db.commit()
                message, keyboard = await render_conversation(db, user_uuid, conversation_id, before_seq)
    except (ValueError, IndexError):
        return
    await ctx["redis"].enqueue_job("send_telegram_message", chat_id, message, keyboard)
