"""Notification delivery preferences + channel health (Feature 1.13).

Only the two PROACTIVE push types are independently toggleable (§1 call 2): briefing and scouring
each gate a background send. Interrupts and task-confirmations are replies inside a live agent turn
on the channel the user is already conversing on — silencing one would hang the run — so they are
not separate opt-outs and get no (inert) columns.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

NotificationType = Literal["briefing", "scouring"]


class TelegramHealthRead(BaseModel):
    """Computed from the link's failure counters (core/notifications/health.py) — never stored."""

    healthy: bool
    consecutive_failures: int
    last_failure_at: datetime | None = None


class NotificationSettingsRead(BaseModel):
    """The per-type Telegram toggle matrix + whether Telegram is linked and, if so, its health.
    In-app delivery is always on (every proactive producer writes the in-app message first), so it
    isn't a toggle here."""

    briefing: bool
    scouring: bool
    telegram_linked: bool
    telegram_health: TelegramHealthRead | None = None  # None when Telegram isn't linked


class NotificationSettingsUpdate(BaseModel):
    """Per-type Telegram toggles; both optional, neither clearable (an explicit null is rejected)."""

    model_config = ConfigDict(extra="forbid")

    briefing: bool | None = None
    scouring: bool | None = None

    @model_validator(mode="after")
    def reject_null(self) -> "NotificationSettingsUpdate":
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self
