from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class Conversation(Base, UUIDMixin, TimestampMixin):
    """A chat thread (Feature 1.10.5). `kind='daily_briefing'` is the day's home for the morning
    briefing and that day's interrupts / task-confirmations / Scouring; `kind='user_started'` is an
    ad-hoc thread the user opens. Conversations are shared across surfaces — in-app and Telegram are
    two windows onto the same set (a message's `channel` records origin).

    **No `SoftDeleteMixin`** — there is no delete path in this slice, so the columns would be unused.
    Deleting a conversation or a single message is deferred to Phase 2 (features 2.7 / 2.8), where it
    is designed together with the surviving extracted-memory tier (N-34).

    `last_activity_at` is the recency key the conversation list orders by; the composite index below
    makes that an index walk with no sort step (its one cost — updating an indexed column on each new
    message defeats HOT — is negligible and autovacuum-reclaimed). The daily-conversation lookup index
    is partial and deliberately NOT unique: one-per-local-day is guarded by the existing briefing
    user-row lock (`core/briefing/jobs.py`), so a westward time-zone change is never blocked (same
    reasoning as `feed_message`'s briefing index)."""

    __tablename__ = "conversation"
    __table_args__ = (
        Index("ix_conversation_user_id_last_activity_at", "user_id", "last_activity_at"),
        Index(
            "ix_conversation_user_id_briefing_date",
            "user_id",
            "briefing_date",
            postgresql_where=text("kind = 'daily_briefing'"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))  # daily_briefing | user_started | clarification
    # daily: the local date (ISO); user-started: auto from the first message, renameable (N-54).
    title: Mapped[str] = mapped_column(String(200))
    # Set at creation (= created_at) and bumped on every new message; the list orders by it.
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        insert_default=lambda: datetime.now(UTC),
        server_default=text("current_timestamp(0)"),
        init=False,
    )
    # Set for daily_briefing (the local day it is the home of); None for user_started.
    briefing_date: Mapped[date | None] = mapped_column(Date, nullable=True, default=None)
    # The running "summarize-the-middle" summary of turns older than the verbatim tail (1.10.7).
    # `summary_through_seq` is the newest message `seq` already folded into it, so each assembly
    # only summarizes the turns that have since dropped out of the tail window (incremental, bounded).
    summary: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    summary_through_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True, default=None)
    # The seq of the last user turn already run through memory extraction (1.10.8). NULL = nothing
    # extracted yet; the debounced batch job only processes user turns with a greater seq, then
    # advances this. Same watermark pattern as `summary_through_seq`.
    extracted_through_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True, default=None)
