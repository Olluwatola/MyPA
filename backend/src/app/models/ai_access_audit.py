import uuid as uuid_pkg

from sqlalchemy import ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class AiAccessAudit(Base, UUIDMixin, TimestampMixin):
    """Metadata-only PHI/PII access trace (engine-1 fix 5): one row each time an AI engine reads a
    user's own records to work over them — here, the memory-extraction engine reading a conversation.
    Records **who/what/why**, never the content: the acting engine, the user, the source read (type +
    id) and the purpose. Plain append rows, no hash-chain (the locked default — the tamper-evident
    chain is reserved for the decision log). Pairs with `ai_decision_log` (what the AI decided/did);
    this is what it accessed."""

    __tablename__ = "ai_access_audit"

    user_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    actor: Mapped[str] = mapped_column(String(40))  # the engine that read, e.g. "extraction"
    source_type: Mapped[str] = mapped_column(String(20))  # conversation | email | calendar | notion
    purpose: Mapped[str] = mapped_column(String(60))  # why it was read, e.g. "memory_extraction"
    # The id of the source read (a conversation id for the extraction engine); nullable for a source
    # that has no single id. Last, because MappedAsDataclass requires defaulted columns after required ones.
    source_id: Mapped[uuid_pkg.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, default=None)
    # The provider's own id (Gmail message, calendar event) for sources that have no UUID.
    source_ref: Mapped[str | None] = mapped_column(String(1024), nullable=True, default=None)
