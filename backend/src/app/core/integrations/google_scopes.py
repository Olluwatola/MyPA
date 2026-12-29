"""What MyPA asks Google for, and whether a connection was actually granted a permission (1.20)."""

from collections.abc import Mapping
from typing import Any

_PREFIX = "https://www.googleapis.com/auth/"
REQUIRED_SCOPES = tuple(
    _PREFIX + name
    for name in ("gmail.readonly", "calendar.readonly", "calendar.events", "gmail.compose", "contacts.readonly")
)
RECONNECT = "Google hasn't given permission for this yet. Tell the user to reconnect Google in Settings."


def has_scope(connection: Mapping[str, Any], name: str) -> bool:
    return _PREFIX + name in (connection.get("scopes") or "").split()
