from decimal import Decimal
from uuid import UUID

from sqlalchemy import ForeignKey, Index, Numeric, String
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class LlmUsage(Base, UUIDMixin, TimestampMixin):
    """One immutable row per real LLM provider call (Feature 1.14): the token + cost ledger.

    Written by `core/llm/usage.py:record_usage` in its own short-lived session, outside the
    caller's transaction — the tokens were spent whether or not the caller's work commits.
    Append-only (no `SoftDeleteMixin`, same reasoning as `conversation`/`message`); `created_at`
    is the call time and the per-user period cursor. `cost_usd` is frozen at write time with the
    `price_version` that set it, so a later rate change never rewrites old money."""

    __tablename__ = "llm_usage"
    __table_args__ = (Index("ix_llm_usage_user_id_created_at", "user_id", "created_at"),)

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    call_type: Mapped[str] = mapped_column(String(40))  # the LlmCallType value
    tier: Mapped[str] = mapped_column(String(10))  # high | medium | low
    provider: Mapped[str] = mapped_column(String(20))  # anthropic | openai | ollama
    model: Mapped[str] = mapped_column(String(80))  # from result.model (the real model used)
    prompt_tokens: Mapped[int] = mapped_column()
    completion_tokens: Mapped[int] = mapped_column()
    total_tokens: Mapped[int] = mapped_column()  # stored, so SUMs need no arithmetic
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))  # money = Numeric, never float
    price_version: Mapped[str] = mapped_column(String(20))  # which price snapshot set cost_usd
