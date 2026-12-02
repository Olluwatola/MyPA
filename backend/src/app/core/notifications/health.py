"""Computed Telegram channel health (Feature 1.13). Pure read over the failure counters the outbound
send job already maintains on `telegram_link` (core/telegram/jobs.py) — no new table, no new write.
Surfaced in-app (the settings matrix / integration badge); the channel is never auto-disabled.
"""

from typing import Any

from ..config import settings


def telegram_channel_health(link: dict[str, Any]) -> dict[str, Any]:
    """`{healthy, consecutive_failures, last_failure_at}` for a linked Telegram channel. Unhealthy
    once the consecutive-failure count reaches the configured threshold (e.g. the user blocked the
    bot); the frontend renders the warning."""
    failures: int = link["consecutive_failure_count"]
    return {
        "healthy": failures < settings.NOTIFICATION_UNHEALTHY_AFTER_FAILURES,
        "consecutive_failures": failures,
        "last_failure_at": link["last_failure_at"],
    }
