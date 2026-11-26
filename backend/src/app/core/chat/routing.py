"""Message routing for the conversation model (Feature 1.10.5).

Not a state machine — the anti-muddle discipline is a hard split:

- **One pure resolver** (`resolve_target_conversation`) that only READS and returns the conversation
  a message belongs to. It writes nothing and mutates no head. The decision is a priority chain:
  `active ?? last_messaged ?? today's conversation`, with `get_or_create_todays_conversation` as the
  terminal (so "nothing exists yet, not even a briefing" lands in today's dated conversation — it is
  the bottom of the chain and cannot be forgotten).
- **Three named transitions** — the ONLY writers of the Telegram head. Nothing else touches it; a
  future feature that needs to move the head adds a function here, it does not write inline elsewhere.

All functions take the caller's `db` and never commit — the caller owns the transaction (the message
write and the head move land together).
"""

import uuid as uuid_pkg
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

from fastcrud.exceptions.http_exceptions import NotFoundException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_conversations import crud_conversations
from ...models.conversation import Conversation
from ...models.telegram_link import TelegramLink
from ...models.user import User
from ...schemas.conversation import ConversationCreateInternal, ConversationRead
from ..briefing.schedule import local_now_for

# ------------------------------------------------------------------ the resolver (reads only)


async def resolve_target_conversation(
    db: AsyncSession,
    user: Mapping[str, Any],
    channel: str,
    *,
    requested_conversation_id: uuid_pkg.UUID | None = None,
    telegram_link: Mapping[str, Any] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Return the conversation a message belongs to, as a `ConversationRead`-shaped dict. Reads and
    returns only — no head mutation, no message write.

    - **in_app + requested id** → that conversation (ownership-checked; `NotFoundException` if it
      isn't this user's). No caller this slice — written for F1.2.
    - **telegram** → `active_conversation_id` ?? `last_messaged_conversation_id` (each only if it
      still resolves to one of the user's conversations) ?? today's conversation.
    - **anything else (nothing active)** → today's dated conversation (the terminal)."""
    now_utc = now_utc or datetime.now(UTC)

    if channel == "in_app" and requested_conversation_id is not None:
        conversation = await crud_conversations.get(
            db=db, id=requested_conversation_id, user_id=user["id"], schema_to_select=ConversationRead
        )
        if conversation is None:
            raise NotFoundException("Conversation not found")
        return conversation  # type: ignore[return-value]

    if channel == "telegram" and telegram_link is not None:
        for candidate_id in (
            telegram_link.get("active_conversation_id"),
            telegram_link.get("last_messaged_conversation_id"),
        ):
            if candidate_id is None:
                continue
            conversation = await crud_conversations.get(
                db=db, id=candidate_id, user_id=user["id"], schema_to_select=ConversationRead
            )
            if conversation is not None:
                return conversation  # type: ignore[return-value]

    return await get_or_create_todays_conversation(db, user, now_utc)


async def _todays_daily_conversation(db: AsyncSession, user_id: uuid_pkg.UUID, today: date) -> dict[str, Any] | None:
    """The newest `daily_briefing` conversation whose `briefing_date` is the user's local today
    (partial index `ix_conversation_user_id_briefing_date`)."""
    stmt = (
        select(Conversation)
        .where(
            Conversation.user_id == user_id,
            Conversation.kind == "daily_briefing",
            Conversation.briefing_date == today,
        )
        .order_by(Conversation.created_at.desc())
        .limit(1)
    )
    row = (await db.execute(stmt)).scalars().first()
    if row is None:
        return None
    return ConversationRead.model_validate(row, from_attributes=True).model_dump()


async def get_or_create_todays_conversation(
    db: AsyncSession, user: Mapping[str, Any], now_utc: datetime
) -> dict[str, Any]:
    """Today's dated conversation, creating it if absent. One-per-local-day is guarded by the same
    user-row lock the briefing uses (`SELECT … FOR UPDATE`), not a unique index, so a westward
    time-zone change is never blocked. Shared by the resolver and the briefing job, so both land in
    the same row. Created with `commit=False` — the caller commits."""
    today = local_now_for(user, now_utc).date()

    existing = await _todays_daily_conversation(db, user["id"], today)
    if existing is not None:
        return existing

    # Lock the user row, then re-check: a concurrent worker (e.g. the briefing) holding the lock may
    # have created today's row between the check above and now.
    await db.execute(select(User.id).where(User.id == user["id"]).with_for_update())
    existing = await _todays_daily_conversation(db, user["id"], today)
    if existing is not None:
        return existing

    created: dict[str, Any] = await crud_conversations.create(
        db=db,
        object=ConversationCreateInternal(
            user_id=user["id"], kind="daily_briefing", title=today.isoformat(), briefing_date=today
        ),
        schema_to_select=ConversationRead,
        commit=False,
    )
    return created


# ------------------------------------------------------------------ the three head transitions


async def on_user_sent(
    db: AsyncSession,
    conversation_id: uuid_pkg.UUID,
    now_utc: datetime,
    *,
    telegram_link_id: uuid_pkg.UUID | None = None,
) -> None:
    """A user message landed in `conversation_id`. Bump the conversation's recency; on Telegram, make
    it the new `last_messaged` head (the home `/reset` returns to)."""
    await db.execute(update(Conversation).where(Conversation.id == conversation_id).values(last_activity_at=now_utc))
    if telegram_link_id is not None:
        await db.execute(
            update(TelegramLink)
            .where(TelegramLink.id == telegram_link_id)
            .values(last_messaged_conversation_id=conversation_id)
        )


async def on_conversation_selected(
    db: AsyncSession, telegram_link_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID
) -> None:
    """The user opened a conversation via `/chats`. Set the transient `active` head — browsing, not
    sending; `/reset` discards it."""
    await db.execute(
        update(TelegramLink).where(TelegramLink.id == telegram_link_id).values(active_conversation_id=conversation_id)
    )


async def on_reset(db: AsyncSession, telegram_link_id: uuid_pkg.UUID) -> None:
    """`/reset` — clear the transient `active` head; the resolver falls back to `last_messaged`."""
    await db.execute(
        update(TelegramLink).where(TelegramLink.id == telegram_link_id).values(active_conversation_id=None)
    )
