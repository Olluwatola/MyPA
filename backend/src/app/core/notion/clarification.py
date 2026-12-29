"""The Notion "insufficient context" question (PRD §5.6 step 6). Unclear blocks are queued, then asked about
in one numbered list a day (1.23): its own `clarification` chat, sent to Telegram too if linked. Every block
in a list is stamped with the chat's creation time plus its line number in microseconds, so a reply is
matched within its own chat and the numbers hold while lines are being settled.
"""

import uuid as uuid_pkg
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from arq import ArqRedis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_access_audits import crud_ai_access_audits
from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...crud.crud_notion_block_sync import crud_notion_block_sync
from ...crud.crud_notion_connection import crud_notion_connection
from ...crud.crud_telegram_link import crud_telegram_link
from ...crud.crud_users import crud_users
from ...models.notion_block_sync import NotionBlockSync
from ...schemas.ai_access_audit import AiAccessAuditCreateInternal
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ...schemas.conversation import ConversationCreateInternal, ConversationRead
from ...schemas.message import MessageCreateInternal, MessageRead
from ..briefing.schedule import local_now_for
from ..chat.routing import on_conversation_selected
from ..config import settings
from ..crypto import decrypt_token
from ..db.database import local_session
from ..logger import logging
from ..realtime.stream import publish_message
from ..utils import cache
from .client import get_block, get_page_title

logger = logging.getLogger(__name__)


LIST_LINE_LIMIT = 80
LIST_LIFETIME = timedelta(days=7)


async def pending_blocks(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID
) -> list[dict[str, Any]]:
    """The blocks of this chat's list that still wait for an answer, with their line numbers."""
    conversation = await crud_conversations.get(
        db=db, id=conversation_id, user_id=user_id, schema_to_select=ConversationRead
    )
    if not conversation or conversation["kind"] != "clarification":
        return []
    asked_at = conversation["created_at"]
    stmt = (
        select(NotionBlockSync)
        .where(
            NotionBlockSync.user_id == user_id,
            NotionBlockSync.clarification_requested_at.between(asked_at, asked_at + timedelta(milliseconds=1)),
        )
        .order_by(NotionBlockSync.clarification_requested_at)
    )
    return [
        {
            # A question asked before 1.23 carries the bare chat time: line 1.
            "number": (row.clarification_requested_at - asked_at) // timedelta(microseconds=1) or 1,
            "id": row.id,
            "notion_block_id": row.notion_block_id,
            "notion_page_id": row.notion_page_id,
        }
        for row in (await db.execute(stmt)).scalars().all()
    ]


async def escalate_insufficient_context(
    db: AsyncSession, user_id: uuid_pkg.UUID, notion_block_sync_id: uuid_pkg.UUID, block_summary: str
) -> None:
    """Queues an unclear block for the next list (the hourly job posts it, so one page's blocks go
    together). A block already asked about, or already queued, is left alone."""
    row = await crud_notion_block_sync.get(db=db, id=notion_block_sync_id)
    if not row or row.get("clarification_requested_at") or row.get("clarification_summary"):
        return
    await crud_notion_block_sync.update(
        db=db, object={"clarification_summary": block_summary.strip() or "a block"}, id=notion_block_sync_id
    )


async def _line_of(token: str, block_id: str) -> str | None:
    """The block's own words, or None when it is gone from Notion or empty."""
    try:
        block = await get_block(token, block_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return None
        raise
    if block.raw.get("archived") or block.raw.get("in_trash"):
        return None
    text = " ".join(block.plain_text.split())
    if len(text) > LIST_LINE_LIMIT:
        text = text[: LIST_LINE_LIMIT - 1].rstrip() + "…"
    return text or None


async def post_due_clarifications(db: AsyncSession, redis: ArqRedis, user_id: uuid_pkg.UUID) -> int:
    """Posts today's list of queued blocks, oldest first. None while an earlier list still has an open
    line (up to 7 days, then its blocks are let go). Returns how many lines went out."""
    user = await crud_users.get(db=db, id=user_id)
    if not user:
        return 0
    now = datetime.now(UTC)
    await db.execute(
        update(NotionBlockSync)
        .where(NotionBlockSync.user_id == user_id, NotionBlockSync.clarification_requested_at < now - LIST_LIFETIME)
        .values(clarification_requested_at=None)
    )
    await db.commit()
    waiting = select(NotionBlockSync.id).where(
        NotionBlockSync.user_id == user_id, NotionBlockSync.clarification_requested_at.is_not(None)
    )
    if (await db.execute(waiting.limit(1))).first():
        return 0
    day_start = local_now_for(user, now).replace(hour=0, minute=0, second=0, microsecond=0)
    if await crud_conversations.count(db=db, user_id=user_id, kind="clarification", created_at__gte=day_start):
        return 0
    connection = await crud_notion_connection.get(db=db, user_id=user_id, revoked_at=None)
    if not connection:
        return 0
    stmt = (
        select(NotionBlockSync.id, NotionBlockSync.notion_block_id, NotionBlockSync.notion_page_id)
        .where(NotionBlockSync.user_id == user_id, NotionBlockSync.clarification_summary.is_not(None))
        .order_by(NotionBlockSync.updated_at, NotionBlockSync.id)
        .limit(settings.NOTION_DAILY_QUESTION_LIMIT)
    )
    token = decrypt_token(connection["access_token"])
    titles: dict[str, str] = {}
    listed: list[tuple[uuid_pkg.UUID, str, str]] = []  # (row id, block id, shown line)
    for sync_id, block_id, page_id in (await db.execute(stmt)).all():
        await crud_ai_access_audits.create(
            db=db,
            object=AiAccessAuditCreateInternal(
                user_id=user_id, actor="chat_agent", source_type="notion", source_ref=block_id,
                purpose="notion_question_list",
            ),
        )
        text = await _line_of(token, block_id)
        if text is None:
            await crud_notion_block_sync.update(db=db, object={"clarification_summary": None}, id=sync_id)
            continue
        if page_id not in titles:
            titles[page_id] = await get_page_title(token, page_id)
        listed.append((sync_id, block_id, f"“{text}” ({titles[page_id]})"))
    if listed:
        await _post_list(db, redis, user_id, listed)
    return len(listed)


async def _post_list(
    db: AsyncSession, redis: ArqRedis, user_id: uuid_pkg.UUID, listed: list[tuple[uuid_pkg.UUID, str, str]]
) -> None:
    link = await crud_telegram_link.get(db=db, user_id=user_id)
    conversation = await crud_conversations.create(
        db=db,
        object=ConversationCreateInternal(
            user_id=user_id, kind="clarification", title=f"Notion questions ({len(listed)})"
        ),
        schema_to_select=ConversationRead,
    )
    lines = "\n".join(f"{number}. {line}" for number, (_, _, line) in enumerate(listed, 1))
    question = f"Which goals do these belong to?\n\n{lines}\n\nReply like: 1 Redis, 2 new task, 3 skip."
    published = await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=user_id,
            conversation_id=conversation["id"],
            role="assistant",
            type="text",
            channel="telegram" if link else "in_app",
            content=question,
        ),
        schema_to_select=MessageRead,
    )
    for number, (sync_id, _, _) in enumerate(listed, 1):
        await crud_notion_block_sync.update(
            db=db,
            object={
                "clarification_requested_at": conversation["created_at"] + timedelta(microseconds=number),
                "clarification_summary": None,
            },
            id=sync_id,
        )
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id, conversation_id=conversation["id"], prompt_version="notion-questions@1", steps=0,
            verified=False,
            tools=[
                {
                    "engine": "notion_questions", "action": "post_list", "count": len(listed),
                    "ids": [block_id for _, block_id, _ in listed],
                }
            ],
        ),
    )
    if link:
        # Make the list's chat the active head so the reply routes there (not today's chat).
        await on_conversation_selected(db, link["id"], conversation["id"])
    await db.commit()
    if cache.client is not None:
        await publish_message(cache.client, user_id, published)
    if link:
        await redis.enqueue_job("send_telegram_message", link["telegram_chat_id"], question)


async def post_queued_clarifications(ctx: dict[str, Any]) -> None:
    """Cron, hourly: the day's list for everyone with queued blocks."""
    async with local_session() as db:
        stmt = select(NotionBlockSync.user_id).where(NotionBlockSync.clarification_summary.is_not(None)).distinct()
        for user_id in (await db.execute(stmt)).scalars().all():
            try:
                await post_due_clarifications(db, ctx["redis"], user_id)
            except Exception:
                logger.exception(f"Posting queued Notion questions failed for user {user_id}.")
                await db.rollback()
