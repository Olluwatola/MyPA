import uuid as uuid_pkg
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class AiAccessAuditCreateInternal(BaseModel):
    """Created internally by an AI engine when it reads a user's records — never posted by a client.
    Metadata only: no content ever lands here."""

    user_id: uuid_pkg.UUID
    actor: str
    source_type: str
    source_id: uuid_pkg.UUID | None = None
    purpose: str
    source_ref: str | None = None


class AiAccessAuditDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AiAccessAuditRead(BaseModel):
    id: uuid_pkg.UUID
    user_id: uuid_pkg.UUID
    actor: str
    source_type: str
    source_id: uuid_pkg.UUID | None
    purpose: str
    created_at: datetime
