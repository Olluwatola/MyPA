import uuid as uuid_pkg
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator

MessageType = Literal["text", "briefing", "interrupt", "task_confirmation", "scouring_suggestion"]
MessageRole = Literal["user", "assistant"]
MessageChannel = Literal["in_app", "telegram"]


class SourceRef(BaseModel):
    """Grounds a briefing bullet/direction in a real item the user owns (1.10.11 §3): the frontend
    renders it as a deep link. `id` is a str (task/goal ids are UUIDs; calendar event ids are Google
    strings). Code validates every returned id against the ids actually passed into the call and drops
    any the model invented — it can't reference an item the user doesn't have."""

    kind: Literal["task", "goal", "event"]
    id: str


class WhatChangedItem(BaseModel):
    """One `what_changed` bullet plus the real items it is based on (1.10.11 §3)."""

    text: Annotated[str, Field(max_length=200)]
    source_refs: list[SourceRef] = Field(default_factory=list)


class FeedOption(BaseModel):
    """One option button on a briefing/interrupt. `id` is given by code ("1", "2", …), never by the AI.
    `source_refs` grounds a briefing direction in the real items it names (1.10.11 §3)."""

    id: str
    label: str
    detail: str | None = None
    source_refs: list[SourceRef] = Field(default_factory=list)


class CalendarEventSnapshot(BaseModel):
    """One of today's calendar events as the briefing saw it — start/end in the user's zone, or
    empty for an all-day event. Kept so the follow-up can use exact times. `id` (Google event id) is
    the source ref a briefing bullet/direction cites."""

    title: str
    start: datetime | None = None
    end: datetime | None = None
    all_day: bool = False
    id: str | None = None


class BriefingPayload(BaseModel):
    what_changed: list[WhatChangedItem]
    quiet_day: bool
    changes_since: datetime
    calendar_status: Literal["ok", "not_connected", "failed"]
    calendar: list[CalendarEventSnapshot]


class InterruptPayload(BaseModel):
    """Payload for a `type="interrupt"` message (Feature 1.11): whether the agent's question takes
    several answers. The option buttons live on `options` (FeedOption, ids assigned by code), the
    paused run on the message's `agent_run_id`. `extra="forbid"` keeps this disjoint from
    BriefingPayload so the `payload` union parses each back to the right type."""

    model_config = ConfigDict(extra="forbid")

    multiselect: bool = False


class ScouringPayload(BaseModel):
    """Payload for a `type="scouring_suggestion"` message (Feature 1.12): the free-time gap being
    offered, and per option id the task behind it — None for the Rest option and the ambient wellness
    option (which create nothing). `extra="forbid"` keeps it disjoint from the other payload types."""

    model_config = ConfigDict(extra="forbid")

    gap_start: datetime
    gap_end: datetime
    option_tasks: dict[str, uuid_pkg.UUID | None]


class BriefingPickDraft(BaseModel):
    """Set by the chat reply step when the user's message answers today's briefing:
    `option` = it picks one of the directions (`option_id` = that direction's id),
    `own_plan` = it states the user's own plan instead."""

    kind: Literal["option", "own_plan"]
    option_id: str | None = None


class ConversationReplyDraft(BaseModel):
    """The chat reply's structured output — used only while today's briefing is still unanswered
    (core/llm/conversation.py); otherwise the reply is plain text."""

    reply: str
    briefing_pick: BriefingPickDraft | None = None


class MessageBase(BaseModel):
    conversation_id: uuid_pkg.UUID
    role: MessageRole
    type: MessageType
    channel: MessageChannel
    content: str
    # Briefings, 1.11 interrupts and 1.12 scouring suggestions each carry their own payload type.
    payload: BriefingPayload | InterruptPayload | ScouringPayload | None = None
    options: list[FeedOption] | None = None
    reply_to_id: uuid_pkg.UUID | None = None
    # The suspended agent run an interrupt message answers (Feature 1.11); null for every other type.
    agent_run_id: uuid_pkg.UUID | None = None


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
    resolved_option_ids: list[str] | None = None  # multi-select interrupt answer (Feature 1.11)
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
    payload: BriefingPayload | InterruptPayload | ScouringPayload | None = None
    options: list[FeedOption] | None = None
    reply_to_id: uuid_pkg.UUID | None = None
    agent_run_id: uuid_pkg.UUID | None = None
    resolved_at: datetime | None = None
    resolved_option_id: str | None = None
    resolved_option_ids: list[str] | None = None
    resolved_text: str | None = None
    resolved_channel: MessageChannel | None = None
    created_at: datetime


class FeedPageRead(BaseModel):
    """The in-app feed page (GET /feed). Newest first; `next_before` is the `seq` to pass as
    `before` for the next (older) page — set whenever a page came back full, so the last page can be
    empty."""

    data: list[MessageRead]
    next_before: int | None = None


class FeedResponseCreate(BaseModel):
    """Answer a message. Single-answer (briefing, single interrupt): exactly one of `option_id` or
    `text`. Multi-select interrupt (Feature 1.11): `option_ids` (the checked ids) and/or `text` —
    at least one — but never together with `option_id`."""

    model_config = ConfigDict(extra="forbid")

    option_id: str | None = None
    option_ids: list[str] | None = None
    text: Annotated[str | None, Field(min_length=1, max_length=2000)] = None

    @model_validator(mode="after")
    def valid_answer(self) -> "FeedResponseCreate":
        if self.option_ids is not None:  # multi-select mode
            if self.option_id is not None:
                raise ValueError("option_ids is for multi-select; don't also send option_id.")
            if not self.option_ids and self.text is None:
                raise ValueError("Pick at least one option or add your own answer.")
        elif (self.option_id is None) == (self.text is None):
            raise ValueError("Send exactly one of option_id or text.")
        return self


class FeedResponseRead(BaseModel):
    """`accepted` is False when the message had already been answered — `message` then shows the
    earlier answer, unchanged."""

    accepted: bool
    message: MessageRead


class ChatMessageCreate(BaseModel):
    """Post a user turn into a conversation (Feature Fb, `POST /conversations/{id}/messages`). The
    assistant reply is produced by the `run_chat_reply` job and arrives over SSE, not in the POST
    response."""

    model_config = ConfigDict(extra="forbid")

    content: Annotated[str, Field(min_length=1, max_length=4000)]


class MessageExtractionRead(MessageRead):
    """What the chat extraction job loads; `handled_titles` is internal, not part of the API shape."""

    handled_titles: list[str] | None = None
