import uuid as uuid_pkg
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_serializer

# Shared payload/option shapes are imported from feed_message for now; Slice 5 (which drops
# feed_message) relocates them here.
from .feed_message import BriefingPayload, FeedOption

MessageType = Literal["text", "briefing", "interrupt", "task_confirmation", "scouring_suggestion"]
MessageRole = Literal["user", "assistant"]
MessageChannel = Literal["in_app", "telegram"]


class MessageBase(BaseModel):
    conversation_id: uuid_pkg.UUID
    role: MessageRole
    type: MessageType
    channel: MessageChannel
    content: str
    # Only briefings carry a payload today; 1.11/1.12 add their payload types to this union.
    payload: BriefingPayload | None = None
    options: list[FeedOption] | None = None
    reply_to_id: uuid_pkg.UUID | None = None


class MessageCreateInternal(MessageBase):
    """Appended internally (the chat/Telegram path, the briefing job). No public Create schema is
    routed in this slice — the in-app POST-a-message endpoint is deferred to F1.2."""

    user_id: uuid_pkg.UUID

    @field_serializer("payload", "options")
    def dump_jsonb_as_json(self, value: Any, _info: Any) -> Any:
        """FastCRUD's create() dumps in Python mode, which would leave datetimes inside the JSONB
        columns — the asyncpg JSONB encoder rejects those (the D-08 lesson). Dump these two in JSON
        mode instead."""
        if value is None:
            return None
        if isinstance(value, list):
            return [item.model_dump(mode="json") for item in value]
        return value.model_dump(mode="json")


class MessageUpdate(BaseModel):
    """Defined for FastCRUD's generic signature — not routed. Answering a message goes through
    `core/feed/resolution.py`, never `crud.update()`."""

    model_config = ConfigDict(extra="forbid")


class MessageUpdateInternal(BaseModel):
    # Never instantiated — internal updates pass plain dicts (decisions-log.md, 2026-09-09).
    resolved_at: datetime | None = None
    resolved_option_id: str | None = None
    resolved_text: str | None = None
    resolved_channel: MessageChannel | None = None


class MessageDelete(BaseModel):
    """Stub — no message deletion in Phase 1 (deferred to Phase 2, feature 2.8)."""

    model_config = ConfigDict(extra="forbid")


class MessageRead(BaseModel):
    id: uuid_pkg.UUID
    seq: int
    conversation_id: uuid_pkg.UUID
    role: MessageRole
    type: MessageType
    channel: MessageChannel
    content: str
    payload: BriefingPayload | None = None
    options: list[FeedOption] | None = None
    reply_to_id: uuid_pkg.UUID | None = None
    resolved_at: datetime | None = None
    resolved_option_id: str | None = None
    resolved_text: str | None = None
    resolved_channel: MessageChannel | None = None
    created_at: datetime
