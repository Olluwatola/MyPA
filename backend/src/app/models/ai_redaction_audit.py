import uuid as uuid_pkg

from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class AiRedactionAudit(Base, UUIDMixin, TimestampMixin):
    """One row per de-identification pass and one per reinsertion (1.16). Counts, categories and
    placeholder labels only — never a masked value."""

    __tablename__ = "ai_redaction_audit"

    user_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    stage: Mapped[str] = mapped_column(String(20))  # pass | reinsertion
    call_type: Mapped[str] = mapped_column(String(40))  # the LLM call the text was for
    source_type: Mapped[str] = mapped_column(String(20))
    count: Mapped[int] = mapped_column(Integer)
    categories: Mapped[dict] = mapped_column(JSONB, default_factory=dict)  # {"PHONE": 1}
    # Phone/SSN/address-shaped text still present after masking, i.e. probably missed.
    backup_hits: Mapped[int] = mapped_column(Integer, default=0)
    placeholders: Mapped[list] = mapped_column(JSONB, default_factory=list)  # ["PERSON_1"]
