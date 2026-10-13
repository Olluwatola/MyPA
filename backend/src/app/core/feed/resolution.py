"""Answering a feed message — once. Generic (no briefing knowledge) so Feature 1.11's
interrupts can reuse it; callers check that the answer is valid for the message first."""

import uuid as uuid_pkg
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ...models.feed_message import FeedMessage


async def resolve_feed_message(
    db: AsyncSession,
    message_id: uuid_pkg.UUID,
    user_id: uuid_pkg.UUID,
    *,
    option_id: str | None,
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
        The feed message being answered.
    user_id: uuid_pkg.UUID
        Its owner.
    option_id: str | None
        The chosen option's id, if any.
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
        update(FeedMessage)
        .where(FeedMessage.id == message_id, FeedMessage.user_id == user_id, FeedMessage.resolved_at.is_(None))
        .values(
            resolved_at=datetime.now(UTC),
            resolved_option_id=option_id,
            resolved_text=text,
            resolved_channel=channel,
        )
        .returning(FeedMessage.id)
    )
    result = await db.execute(stmt)
    accepted = result.scalar_one_or_none() is not None
    await db.commit()
    return accepted
