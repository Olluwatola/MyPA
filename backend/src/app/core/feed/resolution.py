"""Answering a message — once. Generic (no briefing knowledge) so Feature 1.11's
interrupts can reuse it; callers check that the answer is valid for the message first."""

import uuid as uuid_pkg
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ...models.message import Message


async def resolve_message(
    db: AsyncSession,
    message_id: uuid_pkg.UUID,
    user_id: uuid_pkg.UUID,
    *,
    option_id: str | None = None,
    option_ids: list[str] | None = None,
    text: str | None,
    channel: str,
) -> bool:
    """Records the answer and commits. Returns False when the message was already answered
    (or isn't this user's).

    One conditional UPDATE, not FastCRUD's `update()`: that one counts first and writes second,
    so two picks arriving together could both pass its check. Postgres re-checks this `WHERE`
    after waiting on the row lock, so exactly one wins.

    Parameters
    ----------
    db: AsyncSession
        The session to write with.
    message_id: uuid_pkg.UUID
        The message being answered.
    user_id: uuid_pkg.UUID
        Its owner.
    option_id: str | None
        The chosen option's id, if any (single-answer).
    option_ids: list[str] | None
        The checked option ids, if any (multi-select interrupt, Feature 1.11).
    text: str | None
        The user's own words, if any.
    channel: str
        Where the answer came from (`in_app` | `telegram`).

    Returns
    -------
    bool
        Whether this call's answer was saved.
    """
    stmt = (
        update(Message)
        .where(Message.id == message_id, Message.user_id == user_id, Message.resolved_at.is_(None))
        .values(
            resolved_at=datetime.now(UTC),
            resolved_option_id=option_id,
            resolved_option_ids=option_ids,
            resolved_text=text,
            resolved_channel=channel,
        )
        .returning(Message.id)
    )
    result = await db.execute(stmt)
    accepted = result.scalar_one_or_none() is not None
    await db.commit()
    return accepted
