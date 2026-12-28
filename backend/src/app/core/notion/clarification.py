"""The narrow, Notion-specific "insufficient context" escalation (PRD §5.6 step 6). Fold #6
(1.10.7): it no longer sends a one-shot question with goal quick-pick buttons — it opens a
**dedicated clarification conversation** (its own chat, never today's briefing chat) and asks
there, so the chat agent and the user can go back and forth with the Notion tools until the
block is resolved. The old one-shot resolver is gone (N-59 with it).
"""

import uuid as uuid_pkg
from datetime import UTC, datetime
from typing import Any

from arq import ArqRedis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...crud.crud_notion_block_sync import crud_notion_block_sync
from ...crud.crud_telegram_link import crud_telegram_link
from ...crud.crud_users import crud_users
from ...models.notion_block_sync import NotionBlockSync
from ...schemas.conversation import ConversationCreateInternal, ConversationRead
from ...schemas.message import MessageCreateInternal, MessageRead
from ..briefing.schedule import local_now_for
from ..chat.routing import on_conversation_selected
from ..config import settings
from ..db.database import local_session
from ..logger import logging
from ..realtime.stream import publish_message
from ..utils import cache

logger = logging.getLogger(__name__)


async def get_oldest_pending_clarification(db: AsyncSession, user_id: uuid_pkg.UUID) -> dict[str, Any] | None:
    """The single correlation mechanism for "which pending question is this reply/tap
    answering" — routes to the OLDEST outstanding clarification for the user. Known,
    stated limitation: if a user has two blocks awaiting clarification simultaneously, a
    reply/tap could resolve the wrong one — mitigated by including the block's own
    summary in the outbound question (self-contextualizing), not fully solved. A per-
    block correlation id is the natural follow-up if this proves confusing in practice."""
    stmt = (
        select(NotionBlockSync)
        .where(NotionBlockSync.user_id == user_id, NotionBlockSync.clarification_requested_at.is_not(None))
        .order_by(NotionBlockSync.clarification_requested_at.asc())
        .limit(1)
    )
    result = await db.execute(stmt)
    row = result.scalars().first()
    if row is None:
        return None
    return {
        "id": row.id,
        "user_id": row.user_id,
        "notion_block_id": row.notion_block_id,
        "notion_page_id": row.notion_page_id,
    }


def _clarification_title(block_summary: str) -> str:
    text = block_summary.strip() or "Notion block"
    return f"Clarify: {text[:40]}"


async def escalate_insufficient_context(
    db: AsyncSession,
    redis: ArqRedis,
    user_id: uuid_pkg.UUID,
    notion_block_sync_id: uuid_pkg.UUID,
    block_summary: str,
) -> None:
    """Queues the question about an unclear block (1.20). A block already asked about, or already
    queued, is left alone, so editing it never asks twice. Then posts whatever today allows."""
    row = await crud_notion_block_sync.get(db=db, id=notion_block_sync_id)
    if not row or row.get("clarification_requested_at") or row.get("clarification_summary"):
        return
    await crud_notion_block_sync.update(
        db=db, object={"clarification_summary": block_summary.strip() or "a block"}, id=notion_block_sync_id
    )
    await post_due_clarifications(db, redis, user_id)


async def post_due_clarifications(db: AsyncSession, redis: ArqRedis, user_id: uuid_pkg.UUID) -> int:
    """Posts queued questions, oldest first, up to the day's limit (the user's own day). Each gets its
    own `clarification` chat in the web app, and goes to Telegram too if linked. A question counts as
    asked only once it is posted."""
    user = await crud_users.get(db=db, id=user_id)
    if not user:
        return 0
    day_start = local_now_for(user, datetime.now(UTC)).replace(hour=0, minute=0, second=0, microsecond=0)
    asked_today = await crud_conversations.count(
        db=db, user_id=user_id, kind="clarification", created_at__gte=day_start
    )
    room = settings.NOTION_DAILY_QUESTION_LIMIT - asked_today
    if room <= 0:
        return 0
    stmt = (
        select(NotionBlockSync.id, NotionBlockSync.clarification_summary)
        .where(NotionBlockSync.user_id == user_id, NotionBlockSync.clarification_summary.is_not(None))
        .order_by(NotionBlockSync.updated_at.asc())
        .limit(room)
    )
    queued = (await db.execute(stmt)).all()
    link = await crud_telegram_link.get(db=db, user_id=user_id) if queued else None
    for sync_id, summary in queued:
        await _post_question(db, redis, user_id, link, sync_id, summary)
    return len(queued)


async def _post_question(
    db: AsyncSession,
    redis: ArqRedis,
    user_id: uuid_pkg.UUID,
    link: dict[str, Any] | None,
    sync_id: uuid_pkg.UUID,
    block_summary: str,
) -> None:
    conversation = await crud_conversations.create(
        db=db,
        object=ConversationCreateInternal(
            user_id=user_id, kind="clarification", title=_clarification_title(block_summary)
        ),
        schema_to_select=ConversationRead,
    )
    question = (
        f'I found this in your Notion page: "{block_summary}". Which of your goals does it belong to, or is it '
        "something new? Reply here — I can pull up the page if that helps."
    )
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
    await crud_notion_block_sync.update(
        db=db,
        object={"clarification_requested_at": conversation["created_at"], "clarification_summary": None},
        id=sync_id,
    )
    if link:
        # Make the clarification chat the active head so the reply routes there (not today's chat).
        await on_conversation_selected(db, link["id"], conversation["id"])
    await db.commit()
    if cache.client is not None:
        await publish_message(cache.client, user_id, published)
    if link:
        await redis.enqueue_job("send_telegram_message", link["telegram_chat_id"], question)


async def post_queued_clarifications(ctx: dict[str, Any]) -> None:
    """Cron, hourly: the questions an earlier day's limit held back."""
    async with local_session() as db:
        stmt = select(NotionBlockSync.user_id).where(NotionBlockSync.clarification_summary.is_not(None)).distinct()
        for user_id in (await db.execute(stmt)).scalars().all():
            try:
                await post_due_clarifications(db, ctx["redis"], user_id)
            except Exception:
                logger.exception(f"Posting queued Notion questions failed for user {user_id}.")
                await db.rollback()
