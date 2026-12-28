import uuid as uuid_pkg

from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class AiDecisionLog(Base, UUIDMixin, TimestampMixin):
    """Metadata-only trace of one completed chat-agent run (plan §6 / spec §6, engine #1 fix
    extended to #2). One row per run that produced a reply: which tools it called and whether
    each succeeded, the step count, whether the reply went through the verify pass, and the
    prompt/procedure version — so every agent reply traces to the exact prompt. **No user
    content**: tool arguments and message text are never stored here (that's the redaction/PHI
    boundary — N/A for MyPA's single-user own-data agent, see decisions-log). Overlaps 1.14's
    token ledger (which adds tokens/cost per call); these are the basic decision rows."""

    __tablename__ = "ai_decision_log"

    user_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # Nullable (1.10.10): engines with no conversation (Notion classification and the other engine
    # rebuilds) write a decision-log row with conversation_id=None. No default here, so the dataclass
    # field order — and every existing caller that passes it positionally — is unchanged.
    conversation_id: Mapped[uuid_pkg.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversation.id", ondelete="SET NULL"), nullable=True
    )
    prompt_version: Mapped[str] = mapped_column(String(40))
    steps: Mapped[int] = mapped_column(Integer)
    verified: Mapped[bool] = mapped_column(Boolean)
    # [{"tool": "search_tasks", "ok": true}, ...] — tool names + outcomes in call order, no args.
    tools: Mapped[list] = mapped_column(JSONB, default_factory=list)
    # Intake route for chat replies (1.17): simple / agent / plan. None for non-chat engines and resumed runs.
    route: Mapped[str | None] = mapped_column(String(10), nullable=True, default=None)
