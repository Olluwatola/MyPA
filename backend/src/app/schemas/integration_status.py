"""Response shape for `GET /integrations/status` — one read-only summary of every
integration the user can connect, used by the onboarding wizard and Settings. Connection
health is `needs_reconnect`: a connected row whose token died (the provider rejected a
refresh) — distinct from a never-connected or deliberately-disconnected one."""

from datetime import datetime

from pydantic import BaseModel


class GoogleIntegrationStatus(BaseModel):
    """`account` is the connected mailbox address (`external_account_identifier`).
    `needs_reconnect` is True only for a live connection whose token the provider rejected
    (`connected: true, needs_reconnect: true`); a disconnected row is both False."""

    connected: bool
    account: str | None = None
    connected_at: datetime | None = None
    needs_reconnect: bool = False


class TelegramIntegrationStatus(BaseModel):
    connected: bool
    linked_at: datetime | None = None


class NotionIntegrationStatus(BaseModel):
    """`shared_page_count` counts the pages the user picked **and** their sub-pages —
    Notion's search returns both, and both are readable."""

    connected: bool
    workspace_name: str | None = None
    shared_page_count: int = 0
    connected_at: datetime | None = None
    # shortcut: always False — Notion access tokens don't expire and there's no refresh/validate
    # call that can 401 (core/notion/oauth.py is the initial exchange only). Wire a real signal
    # here if Notion ever gains a token that can be rejected mid-use.
    needs_reconnect: bool = False


class IntegrationStatusRead(BaseModel):
    email: GoogleIntegrationStatus
    calendar: GoogleIntegrationStatus
    telegram: TelegramIntegrationStatus
    notion: NotionIntegrationStatus
