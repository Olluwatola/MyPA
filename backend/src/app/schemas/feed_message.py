"""The in-app feed (models/feed_message.py). `FeedMessageRead` is the contract the chat screen
(frontend F1.2) renders: it switches on `type`, draws a briefing's card from `payload` +
`options`, and treats `resolved_at != null` as "answered" (frontend PRD §5.1.2) — the user's
chosen option comes from the `resolved_*` fields, not from a separate row."""

import uuid as uuid_pkg
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator

from ..core.schemas import TimestampSchema, UUIDSchema

FeedMessageType = Literal["text", "briefing", "interrupt", "task_confirmation", "scouring_suggestion"]
FeedRole = Literal["assistant", "user"]
FeedChannel = Literal["in_app", "telegram"]


class FeedOption(BaseModel):
    """One button. `id` is given by code ("1", "2", …), never by the AI."""

    id: str
    label: str
    detail: str | None = None


class CalendarEventSnapshot(BaseModel):
    """One of today's calendar events as the briefing saw it — start/end in the user's zone,
    or empty for an all-day event. Kept so the follow-up can use exact times."""

    title: str
    start: datetime | None = None
    end: datetime | None = None
    all_day: bool = False


class BriefingPayload(BaseModel):
    what_changed: list[str]
    quiet_day: bool
    changes_since: datetime
    calendar_status: Literal["ok", "not_connected", "failed"]
    calendar: list[CalendarEventSnapshot]


class FeedMessageBase(BaseModel):
    role: FeedRole
    type: FeedMessageType
    channel: FeedChannel
    content: str
    # Only briefings carry a payload in 1.10; 1.11/1.12 add their payload types to this union.
    payload: BriefingPayload | None = None
    options: list[FeedOption] | None = None
    reply_to_id: uuid_pkg.UUID | None = None


class FeedMessage(TimestampSchema, FeedMessageBase, UUIDSchema):
    """Full internal shape — never returned directly from a route."""

    seq: int
    user_id: uuid_pkg.UUID
    briefing_date: date | None = None
    resolved_at: datetime | None = None
    resolved_option_id: str | None = None
    resolved_text: str | None = None
    resolved_channel: FeedChannel | None = None


class FeedMessageCreate(FeedMessageBase):
    """Not routed in 1.10 (users can't post messages yet) — kept for the schema hierarchy and
    the future POST-a-message endpoint (rest of B-04)."""

    model_config = ConfigDict(extra="forbid")


class FeedMessageCreateInternal(FeedMessageBase):
    user_id: uuid_pkg.UUID
    briefing_date: date | None = None

    @field_serializer("payload", "options")
    def dump_jsonb_as_json(self, value: Any, _info: Any) -> Any:
        """FastCRUD's create() dumps in Python mode, which would leave datetimes inside the
        JSONB columns — the asyncpg JSONB encoder rejects those (the D-08 lesson). Dump these
        two in JSON mode instead."""
        if value is None:
            return None
        if isinstance(value, list):
            return [item.model_dump(mode="json") for item in value]
        return value.model_dump(mode="json")


class FeedMessageUpdate(BaseModel):
    """Defined for FastCRUD's generic signature — not routed. Answering a message goes through
    `core/feed/resolution.py`, never `crud.update()`."""

    model_config = ConfigDict(extra="forbid")


class FeedMessageUpdateInternal(FeedMessageUpdate):
    # Never instantiated — internal updates pass plain dicts (decisions-log.md, 2026-09-09).
    resolved_at: datetime | None = None
    resolved_option_id: str | None = None
    resolved_text: str | None = None
    resolved_channel: FeedChannel | None = None


class FeedMessageDelete(BaseModel):
    """Stub — not routed (no feed deletion yet; see open item N-34)."""

    model_config = ConfigDict(extra="forbid")


class FeedMessageRead(BaseModel):
    """Flat resolution fields on purpose: FastCRUD selects columns by schema field name, so a
    nested `resolution` object would select nothing."""

    id: uuid_pkg.UUID
    seq: int
    role: FeedRole
    type: FeedMessageType
    channel: FeedChannel
    content: str
    payload: BriefingPayload | None = None
    options: list[FeedOption] | None = None
    reply_to_id: uuid_pkg.UUID | None = None
    briefing_date: date | None = None
    resolved_at: datetime | None = None
    resolved_option_id: str | None = None
    resolved_text: str | None = None
    resolved_channel: FeedChannel | None = None
    created_at: datetime


class FeedPageRead(BaseModel):
    """Newest first. `next_before` is the `seq` to pass as `before` for the next (older) page;
    it's set whenever a page came back full, so the last page can be empty."""

    data: list[FeedMessageRead]
    next_before: int | None = None


class FeedResponseCreate(BaseModel):
    """Answer a feed message: either one of its option ids, or free text — exactly one."""

    model_config = ConfigDict(extra="forbid")

    option_id: str | None = None
    text: Annotated[str | None, Field(min_length=1, max_length=2000)] = None

    @model_validator(mode="after")
    def exactly_one_answer(self) -> "FeedResponseCreate":
        if (self.option_id is None) == (self.text is None):
            raise ValueError("Send exactly one of option_id or text.")
        return self


class FeedResponseRead(BaseModel):
    """`accepted` is False when the message had already been answered — `message` then shows
    the earlier answer, unchanged."""

    accepted: bool
    message: FeedMessageRead
