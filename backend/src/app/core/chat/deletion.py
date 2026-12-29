"""Permanent deletion of chats (issue 23). The database cascades messages and paused runs; what it can't do
is here: taking the quote off tasks and goals made from a chat, and letting go of a Notion block whose
question is being deleted. Learned facts, tasks, goals and briefing rules stay."""

import uuid as uuid_pkg
from datetime import timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...models.conversation import Conversation
from ...models.message import Message
from ...models.notion_block_sync import NotionBlockSync
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal

# kind, occurred_at and confidence stay. The label is the chat title, which is the user's own words.
_SCRUB = """
UPDATE {table} SET origin = origin - ARRAY['ref', 'label', 'url', 'excerpt', 'message_id']
WHERE user_id = :user_id AND origin->>'kind' IN ('conversation', 'chat_agent')
  AND (CAST(:ref AS text) IS NULL OR origin->>'ref' = :ref)
"""
# A question's block is stamped when its chat is created (notion/clarification.py).
_SAME_MOMENT = timedelta(seconds=5)


async def conversation_exists(db: AsyncSession, conversation_id: uuid_pkg.UUID) -> bool:
    """For jobs that were already running when the chat was deleted."""
    found = await db.execute(select(Conversation.id).where(Conversation.id == conversation_id))
    return found.scalar_one_or_none() is not None


async def scrub_conversation_origins(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID | None
) -> None:
    """Every task and goal from this chat (all chats when None), soft-deleted ones included. No commit."""
    params = {"user_id": user_id, "ref": str(conversation_id) if conversation_id else None}
    for table in ("tasks", "goals"):
        await db.execute(text(_SCRUB.format(table=table)), params)


async def _release_questions(db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID | None) -> None:
    """A deleted question can't be answered, so its Notion block stops waiting for one."""
    stmt = update(NotionBlockSync).where(
        NotionBlockSync.user_id == user_id, NotionBlockSync.clarification_requested_at.is_not(None)
    )
    if conversation_id:
        row = (
            await db.execute(
                select(Conversation.kind, Conversation.created_at).where(Conversation.id == conversation_id)
            )
        ).one()
        if row.kind != "clarification":
            return
        stmt = stmt.where(
            NotionBlockSync.clarification_requested_at.between(
                row.created_at - _SAME_MOMENT, row.created_at + _SAME_MOMENT
            )
        )
    await db.execute(stmt.values(clarification_requested_at=None))


async def delete_conversations(
    db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID | None = None
) -> int:
    """Deletes one of the user's chats, or all of them when no id is given, in one transaction with its
    log line (ids and counts only). The caller checks ownership. Returns how many chats went."""
    mine = [Conversation.user_id == user_id]
    theirs = [Message.user_id == user_id]
    if conversation_id:
        mine.append(Conversation.id == conversation_id)
        theirs.append(Message.conversation_id == conversation_id)
    messages = (await db.execute(select(func.count()).select_from(Message).where(*theirs))).scalar_one()

    await _release_questions(db, user_id, conversation_id)
    await scrub_conversation_origins(db, user_id, conversation_id)
    deleted = (await db.execute(delete(Conversation).where(*mine).returning(Conversation.id))).all()
    await crud_ai_decision_logs.create(
        db=db,
        object=AiDecisionLogCreateInternal(
            user_id=user_id, conversation_id=None, prompt_version="user-delete", steps=0, verified=False,
            tools=[
                {
                    "tool": "delete_conversation" if conversation_id else "clear_all",
                    "ok": True,
                    "id": str(conversation_id) if conversation_id else None,
                    "conversations": len(deleted),
                    "messages": messages,
                }
            ],
        ),
        commit=False,
    )
    await db.commit()
    return len(deleted)
