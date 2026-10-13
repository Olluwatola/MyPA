import uuid as uuid_pkg
from typing import Literal

from pydantic import BaseModel

from ..core.schemas import TimestampSchema, UUIDSchema


class ConversationMessageBase(BaseModel):
    user_id: uuid_pkg.UUID
    role: Literal["user", "assistant"]
    channel: Literal["in_app", "telegram"]
    content: str


class ConversationMessageCreate(ConversationMessageBase):
    """Append-only — created internally by the webhook/jobs, never posted directly by a
    client. Reused for FastCRUD's Update/UpdateInternal/Delete generic slots too (same
    trick as `MemoryExtractionRecordCreate`/`EmbeddingCreate`): rows are only ever
    created or hard-deleted in bulk by the retention cron, never individually updated."""


class ConversationMessageRead(TimestampSchema, ConversationMessageBase, UUIDSchema):
    pass


class BriefingPickDraft(BaseModel):
    """Set by the chat reply step when the user's message answers today's briefing:
    `option` = it picks one of the directions (`option_id` = that direction's id),
    `own_plan` = it states the user's own plan instead."""

    kind: Literal["option", "own_plan"]
    option_id: str | None = None


class ConversationReplyDraft(BaseModel):
    """The chat reply's structured output — used only while today's briefing is still
    unanswered (core/llm/conversation.py); otherwise the reply is plain text."""

    reply: str
    briefing_pick: BriefingPickDraft | None = None
