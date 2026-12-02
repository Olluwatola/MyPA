import uuid as uuid_pkg
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ..core.schemas import TimestampSchema, UUIDSchema

ConversationKind = Literal["daily_briefing", "user_started", "clarification"]


class ConversationBase(BaseModel):
    kind: ConversationKind
    title: str
    briefing_date: date | None = None


class ConversationCreate(BaseModel):
    """Public input for `POST /conversations` (Feature Fb): a blank `user_started` thread. `title` is
    optional — left out, it defaults to a placeholder that the first message auto-replaces (N-54)."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = None


class ConversationCreateInternal(ConversationBase):
    """Created internally (the routing rule's get-or-create, the briefing job). `last_activity_at`
    is set by the DB default at creation, then bumped by the `send` transition."""

    user_id: uuid_pkg.UUID


class ConversationUpdate(BaseModel):
    """Public update — only the title is user-editable (rename, N-54). Routed from the
    conversation-navigation work, not this slice."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = None


class ConversationUpdateInternal(BaseModel):
    title: str | None = None
    last_activity_at: datetime | None = None
    summary: str | None = None
    summary_through_seq: int | None = None
    extracted_through_seq: int | None = None


class ConversationDelete(BaseModel):
    """Stub — no deletion in Phase 1 (deferred to Phase 2, features 2.7/2.8)."""

    model_config = ConfigDict(extra="forbid")


class ConversationRead(TimestampSchema, ConversationBase, UUIDSchema):
    user_id: uuid_pkg.UUID
    last_activity_at: datetime
    summary: str | None = None
    summary_through_seq: int | None = None
    extracted_through_seq: int | None = None
