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
from ...models.notion_block_sync import NotionBlockSync
from ...schemas.conversation import ConversationCreateInternal, ConversationRead
from ...schemas.message import MessageCreateInternal
from ..chat.routing import on_conversation_selected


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
    """Always persists the "already asked" flag first, regardless of channel availability — this is
    what stops stage 3 from firing a second clarifying interrupt on a later event while one is
    already outstanding (see PRD §6.5). Then (fold #6) opens a dedicated `clarification`
    conversation, posts the opening question there, and makes it the Telegram active head so the
    user's reply routes to it and the chat agent resolves it with the Notion tools."""
    await crud_notion_block_sync.update(
        db=db, object={"clarification_requested_at": datetime.now(UTC)}, id=notion_block_sync_id
    )

    link = await crud_telegram_link.get(db=db, user_id=user_id)
    if not link:
        # No channel to ask through yet — no in-app equivalent exists this slice (PRD's
        # own accepted gap). The block stays unresolved until a future event or a
        # Telegram link appears.
        return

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
    await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=user_id,
            conversation_id=conversation["id"],
            role="assistant",
            type="text",
            channel="telegram",
            content=question,
        ),
    )
    # Make the clarification chat the active head so the reply routes there (not today's chat).
    await on_conversation_selected(db, link["id"], conversation["id"])
    await db.commit()
    await redis.enqueue_job("send_telegram_message", link["telegram_chat_id"], question)
