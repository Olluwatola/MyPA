"""Gmail API calls — plain `httpx`, per-user-token calls (no SDK-vs-hand-roll tension
for these; only the Pub/Sub client itself gets the SDK exception, see pubsub.py).
"""

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import getaddresses
from html.parser import HTMLParser
from typing import Any

import httpx

from ...schemas.item_origin import ItemOrigin
from ..utils.http_retry import execute_with_retry

GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"

# Concrete, correct ingestion query — real recent, flagged mail only, not the whole inbox.
EMAIL_INGESTION_QUERY = "newer_than:14d (is:starred OR is:important)"

# A history delta doesn't respect the `is:starred OR is:important` filter above — the
# caller re-checks each candidate against these client-side (see jobs.py).
TARGET_LABEL_IDS = {"STARRED", "IMPORTANT"}

# Widened vs the LLM providers' 429-only policy — safe here since every call below is
# either an idempotent GET or a watch/stop call, unlike a billable LLM completion.
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503})


class GmailHistoryExpiredError(Exception):
    """Raised on a 404 from users.history.list — history IDs retain only ~1 week; the
    caller falls back to a fresh `gmail_list_messages` call."""


def _headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


async def _get(access_token: str, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.get(
                f"{GMAIL_API_BASE}{path}", headers=_headers(access_token), params=params, timeout=30.0
            )

        return await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)


async def _post(access_token: str, path: str, json: dict[str, Any] | None = None) -> httpx.Response:
    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.post(f"{GMAIL_API_BASE}{path}", headers=_headers(access_token), json=json, timeout=30.0)

        return await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)


async def gmail_watch(access_token: str, topic_name: str) -> dict[str, Any]:
    """Registers (or renews) a `users.watch()` push subscription. Returns Gmail's
    response, which carries `historyId` and `expiration` (epoch ms)."""
    response = await _post(access_token, "/watch", json={"topicName": topic_name, "labelIds": ["INBOX"]})
    response.raise_for_status()
    data: dict[str, Any] = response.json()
    return data


async def gmail_stop_watch(access_token: str) -> None:
    response = await _post(access_token, "/stop")
    response.raise_for_status()


async def gmail_get_profile(access_token: str) -> dict[str, Any]:
    """Returns Gmail's profile, notably `emailAddress` — used as the connection's
    `external_account_identifier`."""
    response = await _get(access_token, "/profile")
    response.raise_for_status()
    data: dict[str, Any] = response.json()
    return data


async def gmail_list_messages(access_token: str, query: str = EMAIL_INGESTION_QUERY) -> list[dict[str, Any]]:
    response = await _get(access_token, "/messages", params={"q": query})
    response.raise_for_status()
    data: dict[str, Any] = response.json()
    messages: list[dict[str, Any]] = data.get("messages", [])
    return messages


async def gmail_get_message(access_token: str, message_id: str) -> dict[str, Any]:
    response = await _get(access_token, f"/messages/{message_id}", params={"format": "full"})
    response.raise_for_status()
    data: dict[str, Any] = response.json()
    return data


async def gmail_list_history(access_token: str, start_history_id: str) -> list[dict[str, Any]]:
    params = {"startHistoryId": start_history_id, "historyTypes": "messageAdded"}
    history: list[dict[str, Any]] = []
    while True:  # every page — the caller advances its position past the whole delta
        response = await _get(access_token, "/history", params=params)
        if response.status_code == 404:
            raise GmailHistoryExpiredError(f"History ID {start_history_id} has expired (>~1 week retention).")
        response.raise_for_status()
        data: dict[str, Any] = response.json()
        history.extend(data.get("history", []))
        if not data.get("nextPageToken"):
            return history
        params = {**params, "pageToken": data["nextPageToken"]}


def message_matches_ingestion_labels(message: dict[str, Any]) -> bool:
    """Client-side re-check that a history-delta candidate actually carries a
    STARRED/IMPORTANT label — a history delta doesn't respect the `q=` filter used by
    `gmail_list_messages`."""
    label_ids = set(message.get("labelIds", []) or [])
    return bool(label_ids & TARGET_LABEL_IDS)


def parse_gmail_message(message: dict[str, Any]) -> str:
    """Extracts headers + decoded body into one content string for the extraction
    pipeline."""
    payload = message.get("payload", {})
    headers = {h["name"]: h["value"] for h in payload.get("headers", [])}
    subject = headers.get("Subject", "")
    sender = headers.get("From", "")
    body_text = _extract_body(payload)

    return "\n".join([f"From: {sender}", f"Subject: {subject}", "", body_text])


@dataclass(frozen=True)
class Recipients:
    to: str
    cc: str
    account_address: str | None = None  # the connected Gmail address

    def header(self) -> str:
        # shortcut: a very long list is cut; the role is still worked out from all of it.
        return "\n".join(f"{name}: {value[:1000]}" for name, value in (("To", self.to), ("Cc", self.cc)) if value)


def gmail_recipients(message: dict[str, Any], account_address: str | None) -> Recipients:
    headers = {h["name"].lower(): h["value"] for h in message.get("payload", {}).get("headers", [])}
    return Recipients(to=headers.get("to", ""), cc=headers.get("cc", ""), account_address=account_address)


def recipient_role(recipients: Recipients, own_addresses: list[str]) -> str | None:
    """"to", "cc" or "neither"; None when the message has no recipient headers at all."""
    if not recipients.to and not recipients.cc:
        return None
    own = {address.lower() for address in own_addresses}
    for role, value in (("to", recipients.to), ("cc", recipients.cc)):
        if any(address.lower() in own for _, address in getaddresses([value])):
            return role
    return "neither"


def gmail_sent_at(message: dict[str, Any]) -> datetime | None:
    internal_ms = message.get("internalDate")
    return datetime.fromtimestamp(int(internal_ms) / 1000, UTC) if internal_ms else None


def gmail_message_origin(message: dict[str, Any]) -> ItemOrigin:
    """Where a task/goal extracted from this message came from (1.17): ids, "Subject — From", the
    received time and a link to the thread. No body text — the excerpt comes from extraction."""
    headers = {h["name"]: h["value"] for h in message.get("payload", {}).get("headers", [])}
    label = " — ".join(part for part in (headers.get("Subject"), headers.get("From")) if part) or None
    thread_id = message.get("threadId")
    return ItemOrigin(
        kind="email",
        ref=message.get("id"),
        label=label,
        occurred_at=gmail_sent_at(message),
        url=f"https://mail.google.com/mail/u/0/#all/{thread_id}" if thread_id else None,
    )


def _extract_body(payload: dict[str, Any]) -> str:
    """Prefer plain text anywhere in the MIME tree; fall back to the HTML part stripped to text so
    an HTML-only email (N-53) doesn't reach extraction with an empty body."""
    plain = _find_part(payload, "text/plain")
    if plain:
        return plain
    html = _find_part(payload, "text/html")
    if html:
        return _html_to_text(html)
    return ""


def _find_part(payload: dict[str, Any], mime_type: str) -> str:
    """First decoded body of `mime_type` found depth-first (handles nested multipart/alternative)."""
    if payload.get("mimeType") == mime_type and payload.get("body", {}).get("data"):
        return _decode_body(payload["body"]["data"])
    for part in payload.get("parts", []) or []:
        found = _find_part(part, mime_type)
        if found:
            return found
    return ""


class _HtmlTextExtractor(HTMLParser):
    """Collects text nodes, dropping <script>/<style> content. shortcut: whitespace-collapsed to one
    blob — no table/list structure; add a real HTML lib only if real emails turn out messy."""

    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._chunks.append(data)

    def text(self) -> str:
        return " ".join("".join(self._chunks).split())


def _html_to_text(html: str) -> str:
    parser = _HtmlTextExtractor()
    parser.feed(html)
    return parser.text()


def _decode_body(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


async def gmail_search(access_token: str, query: str, limit: int) -> list[str]:
    """Ids of the newest messages matching a Gmail search."""
    response = await _get(access_token, "/messages", params={"q": query, "maxResults": limit})
    response.raise_for_status()
    return [m["id"] for m in response.json().get("messages", [])]


async def gmail_create_draft(access_token: str, raw: str, thread_id: str | None) -> str:
    """Saves a draft and returns its id. Nothing in MyPA sends mail: there is deliberately no send call."""
    message: dict[str, Any] = {"raw": raw} | ({"threadId": thread_id} if thread_id else {})
    response = await _post(access_token, "/drafts", json={"message": message})
    response.raise_for_status()
    draft_id: str = response.json()["id"]
    return draft_id
