import uuid as uuid_pkg

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class ToolGrant(Base, UUIDMixin, TimestampMixin):
    """A permanent "always allow this action" grant (plan §3.1 / §6). When the user taps
    "♾ Always" on a confirm keyboard, that write tool no longer suspends the run for them —
    it runs inline like a read tool. One row per (user, tool); `tool_name` is the action type
    (the tool's registry name). CASCADE on the user; revoking a grant is a hard delete."""

    __tablename__ = "tool_grant"
    __table_args__ = (UniqueConstraint("user_id", "tool_name", name="uq_tool_grant_user_tool"),)

    user_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    tool_name: Mapped[str] = mapped_column(String(64))
