"""Morning briefing (Feature 1.10): the LLM's output shape, the settings routes and the
"today's briefing" route. The briefing row itself is a `feed_message` (schemas/feed_message.py)."""

from datetime import datetime, time
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .message import MessageRead, SourceRef, WhatChangedItem
from .user import IanaTimezone


class BriefingDirectionDraft(BaseModel):
    label: Annotated[str, Field(min_length=2, max_length=40, description="2-4 words, e.g. 'Deadline first'")]
    detail: Annotated[str, Field(min_length=5, max_length=200, description="One sentence: what to start with and why")]
    source_refs: list[SourceRef] = Field(
        default_factory=list, description="The real tasks/goals/events this direction names (cite their [kind:id] tags)"
    )


class BriefingDraft(BaseModel):
    """The `high`-tier briefing call's tool schema. Option ids are added by code afterwards; the
    model cites source refs by the [kind:id] tags shown in the facts, and code drops any it invents."""

    what_changed: Annotated[
        list[WhatChangedItem],
        Field(max_length=5, description="At most 5 short bullets on what changed that matters today"),
    ]
    directions: Annotated[
        list[BriefingDirectionDraft],
        Field(min_length=2, max_length=3, description="2 or 3 different ways to approach today"),
    ]


class BriefingSettingsRead(BaseModel):
    briefing_enabled: bool
    briefing_time: time
    timezone: str
    briefing_telegram_enabled: bool
    # The user's hours (1.20). `work_days` is Monday=0.
    awake_start: time
    awake_end: time
    work_start: time
    work_end: time
    work_days: list[int]
    nicknames: str = ""
    # UTC instant of the next briefing; None when the briefing is off.
    next_briefing_at: datetime | None = None


class BriefingSettingsUpdate(BaseModel):
    """All optional; none of the four can be cleared, so an explicit `null` is rejected.
    `briefing_time` is a local wall-clock time; seconds are dropped."""

    model_config = ConfigDict(extra="forbid")

    briefing_enabled: bool | None = None
    briefing_time: time | None = None
    timezone: IanaTimezone | None = None
    briefing_telegram_enabled: bool | None = None
    awake_start: time | None = None
    awake_end: time | None = None
    work_start: time | None = None
    work_end: time | None = None
    work_days: list[Annotated[int, Field(ge=0, le=6)]] | None = None
    nicknames: Annotated[str, Field(max_length=100)] | None = None

    @field_validator("work_days")
    @classmethod
    def each_day_once(cls, value: list[int] | None) -> list[int] | None:
        return None if value is None else sorted(set(value))

    @field_validator("briefing_time", "awake_start", "awake_end", "work_start", "work_end")
    @classmethod
    def whole_minutes(cls, value: time | None) -> time | None:
        if value is None:
            return None
        return value.replace(second=0, microsecond=0, tzinfo=None)

    @model_validator(mode="after")
    def reject_null(self) -> "BriefingSettingsUpdate":
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class TodayBriefingRead(BaseModel):
    """`briefing` is null until today's briefing exists — `next_briefing_at` lets the screen
    say when it will arrive."""

    briefing: MessageRead | None = None
    briefing_enabled: bool
    next_briefing_at: datetime | None = None
