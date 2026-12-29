"""Where a task or goal came from (Feature 1.17): one shared shape stored as the nullable `origin`
JSONB on `tasks` and `goals`, written once at create time. Manual items have no origin
(`source = manual` already says it). Notion origins never carry an excerpt (raw Notion text is
never persisted)."""

import uuid as uuid_pkg
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, field_validator

OriginKind = Literal["email", "calendar", "conversation", "chat_agent", "notion", "onboarding"]
EXCERPT_MAX_CHARS = 200


class ItemOrigin(BaseModel):
    kind: OriginKind
    ref: str | None = None  # Gmail message id / event id / conversation id / Notion block id
    label: str | None = None
    occurred_at: datetime | None = None
    url: str | None = None
    excerpt: str | None = None
    confidence: float | None = None
    message_id: uuid_pkg.UUID | None = None

    @field_validator("excerpt")
    @classmethod
    def cap_excerpt(cls, value: str | None) -> str | None:
        return value.strip()[:EXCERPT_MAX_CHARS] or None if value else None

    def as_json(self) -> dict[str, Any]:
        """The JSONB form written to `tasks.origin` / `goals.origin`."""
        return self.model_dump(mode="json", exclude_none=True)
