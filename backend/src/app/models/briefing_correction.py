from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class BriefingCorrection(Base, UUIDMixin, TimestampMixin):
    """A standing correction the user gave on a past briefing ("deadlines first", "stop surfacing X").
    Feature 1.10.11 §2b: the newest non-invalidated ones are injected into each new briefing so it
    learns. `invalidated_at` is set when a later correction supersedes this one (or it ages out);
    `created_at` (TimestampMixin) is the recency key the retrieve orders by."""

    __tablename__ = "briefing_correction"

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    text: Mapped[str] = mapped_column(Text)
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
