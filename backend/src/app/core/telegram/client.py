"""Telegram Bot API calls — plain `httpx`, same retry pattern as google_calendar.py."""

from typing import Any

import httpx

from ..config import settings
from ..utils.http_retry import execute_with_retry

TELEGRAM_API_BASE = "https://api.telegram.org"
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503})
# shortcut: Telegram allows 4096 UTF-16 units; the margin covers some emoji. Count units if replies get emoji-heavy.
MAX_MESSAGE_CHARS = 4000


def split_message(text: str) -> list[str]:
    """Cuts a long reply into sendable parts, at a line break where there is one."""
    parts: list[str] = []
    while len(text) > MAX_MESSAGE_CHARS:
        cut = text.rfind("\n", 1, MAX_MESSAGE_CHARS)
        cut = cut if cut > 0 else MAX_MESSAGE_CHARS
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return [*parts, text]


def _api_url(method: str) -> str:
    token = settings.TELEGRAM_BOT_TOKEN.get_secret_value()
    return f"{TELEGRAM_API_BASE}/bot{token}/{method}"


def build_inline_keyboard(buttons: list[list[tuple[str, str]]]) -> dict[str, Any]:
    """Generic inline-keyboard primitive — no live consumer this slice. Each
    `(text, callback_data)` pair becomes one button; each inner list is one row."""
    return {
        "inline_keyboard": [
            [{"text": text, "callback_data": callback_data} for text, callback_data in row] for row in buttons
        ]
    }


async def telegram_send_message(chat_id: int, text: str, reply_markup: dict[str, Any] | None = None) -> None:
    """Long text goes as several messages, buttons on the last. A retried job resends parts already sent."""
    parts = split_message(text)
    async with httpx.AsyncClient() as client:
        for index, part in enumerate(parts):
            payload: dict[str, Any] = {"chat_id": chat_id, "text": part}
            if reply_markup is not None and index == len(parts) - 1:
                payload["reply_markup"] = reply_markup

            async def _call(body: dict[str, Any] = payload) -> httpx.Response:
                return await client.post(_api_url("sendMessage"), json=body, timeout=30.0)

            response = await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)
            response.raise_for_status()


async def telegram_clear_buttons(chat_id: int, message_id: int) -> None:
    """Takes the buttons off an answered question."""
    payload = {"chat_id": chat_id, "message_id": message_id}
    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.post(_api_url("editMessageReplyMarkup"), json=payload, timeout=30.0)

        response = await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)
    response.raise_for_status()


async def telegram_answer_callback_query(callback_query_id: str, text: str | None = None) -> None:
    """Clears the tap spinner on an inline-keyboard button — Telegram expects every
    `callback_query` to be answered even when there's nothing to show the user."""
    payload: dict[str, Any] = {"callback_query_id": callback_query_id}
    if text is not None:
        payload["text"] = text

    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.post(_api_url("answerCallbackQuery"), json=payload, timeout=30.0)

        response = await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)
    response.raise_for_status()


async def telegram_set_webhook(webhook_url: str, secret_token: str) -> None:
    """`allowed_updates=["message", "callback_query"]` — `callback_query` added for
    Feature 1.7's Notion clarification quick-pick buttons; `edited_message`/etc still
    unsubscribed. Called once per environment via `scripts/set_telegram_webhook.py`,
    never on the request/job path. Re-running this script against a live bot is required
    for the `callback_query` addition to actually take effect on Telegram's side."""
    payload = {"url": webhook_url, "secret_token": secret_token, "allowed_updates": ["message", "callback_query"]}

    async with httpx.AsyncClient() as client:

        async def _call() -> httpx.Response:
            return await client.post(_api_url("setWebhook"), json=payload, timeout=30.0)

        response = await execute_with_retry(_call, retryable_status_codes=RETRYABLE_STATUS_CODES)
    response.raise_for_status()
