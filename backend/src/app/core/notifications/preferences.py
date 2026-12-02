"""The one place a proactive notification type maps to its per-channel toggle (Feature 1.13). Every
proactive Telegram gate (briefing, scouring) reads through here instead of its column inline, so the
settings API and the delivery paths can never disagree about what's on.
"""

from collections.abc import Mapping
from typing import Any

from ...schemas.notification import NotificationType

# NotificationType → the `users` column that gates its Telegram delivery.
TELEGRAM_TYPE_COLUMN: dict[NotificationType, str] = {
    "briefing": "briefing_telegram_enabled",
    "scouring": "scouring_telegram_enabled",
}


def telegram_type_enabled(user: Mapping[str, Any], notif_type: NotificationType) -> bool:
    """Whether this user has Telegram delivery on for `notif_type`. In-app is always on and never
    gated here."""
    return bool(user[TELEGRAM_TYPE_COLUMN[notif_type]])
