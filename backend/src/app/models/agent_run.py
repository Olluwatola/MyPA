import uuid as uuid_pkg

from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class AgentRun(Base, UUIDMixin, TimestampMixin):
    """A chat-agent run that had to pause for the user's confirmation (plan §3.1). The ARQ
    job can't block for a human, so a write tool call that isn't permanently granted persists
    the run here (`status='awaiting_confirmation'`) and ends the job; the confirm tap resumes
    it. `state` is the serialized loop: the transcript so far, the still-pending tool calls
    (the write awaiting confirmation is the first), the step count, tier and max budget — the
    exact shape `core/llm/agent.py::resume_agent` reads back. No `SoftDeleteMixin`: a run is
    transient, moved straight to `status='done'` once resolved (kept for the decision log)."""

    __tablename__ = "agent_run"
    __table_args__ = (Index("ix_agent_run_user_status", "user_id", "status"),)

    user_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversation.id", ondelete="CASCADE")
    )
    status: Mapped[str] = mapped_column(String(24))  # running | awaiting_confirmation | done
    state: Mapped[dict] = mapped_column(JSONB)
