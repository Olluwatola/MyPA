import uuid as uuid_pkg
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class IntegrationConnection(Base, UUIDMixin, TimestampMixin):
    """One row per (user, type, provider) — email and calendar are always two separate
    rows even when Google issues one combined token pair for both (see
    `api/v1/integrations_google.py`). The unique constraint below is plain, not
    partial-on-`revoked_at IS NULL` (the opposite choice from
    `ix_users_oauth_identity`) — connect/callback must upsert, never insert a second row
    for the same user+type+provider, so that disconnecting one type can never leave two
    rows both claiming overlapping ingested history. See decisions-log.md."""

    __tablename__ = "integration_connection"
    __table_args__ = (
        UniqueConstraint("user_id", "type", "provider", name="uq_integration_connection_user_type_provider"),
    )

    user_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(20))  # "email" | "calendar"
    provider: Mapped[str] = mapped_column(String(20))  # "google" | "outlook" (outlook unused this slice)
    access_token: Mapped[str] = mapped_column(Text)  # Fernet ciphertext
    # Every datetime column carries an explicit DateTime(timezone=True): a bare
    # `Mapped[datetime]` is a naive TIMESTAMP on the SQLAlchemy/asyncpg side, and writing this
    # codebase's aware `datetime.now(UTC)` values raised asyncpg's DataError (D-05, reproduced
    # on the real Postgres in Feature 1.10; see models/notion_connection.py).
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # Maps an inbound Gmail Pub/Sub notification (payload carries only the mailbox
    # address, never a user_id) back to a connection row. Doubles as Calendar's
    # primary-calendar id.
    external_account_identifier: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True, default=None
    )

    refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    scopes: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)

    # Set when a token refresh is rejected by the provider (invalid_grant / 400 / 401) on a
    # still-live (non-revoked) row — a dead token the user must reconnect to recover. Cleared
    # (back to None) on any successful refresh or on reconnect. Surfaced as `needs_reconnect`
    # by GET /integrations/status.
    reconnect_required_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # Watch/subscription renewal state (both mechanisms expire — see jobs.py's
    # renew_watches_before_expiry).
    watch_channel_id: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)  # Calendar only
    watch_resource_id: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)  # Calendar only
    watch_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )  # both
    history_id: Mapped[str | None] = mapped_column(String(50), nullable=True, default=None)  # Gmail only
    # Calendar only, Fernet ciphertext
    channel_token: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
