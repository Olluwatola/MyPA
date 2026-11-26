from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class TelegramLink(Base, UUIDMixin, TimestampMixin):
    """1:1 user <-> Telegram chat mapping for the single shared Bot API bot. No
    `revoked_at` column (deliberate, unlike `IntegrationConnection`) — unlinking hard-
    deletes the row instead of soft-revoking it (see api/v1/telegram_link.py)."""

    __tablename__ = "telegram_link"

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True
    )
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    # Explicit DateTime(timezone=True): a bare `Mapped[datetime]` is naive on the
    # SQLAlchemy/asyncpg side and rejected this codebase's aware values (D-05, reproduced on
    # the real Postgres in Feature 1.10; see models/notion_connection.py).
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # Channel-health signal, updated by the outbound send job (core/telegram/jobs.py) —
    # incremented on failure, reset on success. No "surfaced in-app" UI yet.
    consecutive_failure_count: Mapped[int] = mapped_column(default=0)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)

    # Feature 1.10.5 conversation navigation (B-13). `active_conversation_id` = the head the user is
    # currently viewing (transient — `/reset` clears it); `last_messaged_conversation_id` = the
    # conversation they last *sent* to (the durable home `/reset` returns to). Only the three named
    # transitions in core/chat/routing.py write these. Unindexed on purpose — telegram_link is 1 row
    # per user, so the SET NULL reverse-lookups are trivial.
    active_conversation_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("conversation.id", ondelete="SET NULL"), nullable=True, default=None
    )
    last_messaged_conversation_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("conversation.id", ondelete="SET NULL"), nullable=True, default=None
    )
