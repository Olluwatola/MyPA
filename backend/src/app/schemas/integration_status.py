"""Response shape for `GET /integrations/status` — one read-only summary of every
integration the user can connect, used by the onboarding wizard and (later) Settings.
Connection health ("reconnect required") is not part of it yet."""

from datetime import datetime

from pydantic import BaseModel


class GoogleIntegrationStatus(BaseModel):
    """`account` is the connected mailbox address (`external_account_identifier`)."""

    connected: bool
    account: str | None = None
    connected_at: datetime | None = None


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


class IntegrationStatusRead(BaseModel):
    email: GoogleIntegrationStatus
    calendar: GoogleIntegrationStatus
    telegram: TelegramIntegrationStatus
    notion: NotionIntegrationStatus
