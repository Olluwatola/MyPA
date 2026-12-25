import uuid as uuid_pkg
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class AiRedactionAuditCreateInternal(BaseModel):
    """Created internally around an LLM call — never posted by a client. No content."""

    user_id: uuid_pkg.UUID
    stage: Literal["pass", "reinsertion"]
    call_type: str
    source_type: str
    count: int
    categories: dict[str, int] = {}
    backup_hits: int = 0
    placeholders: list[str] = []


class AiRedactionAuditDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AiRedactionAuditRead(AiRedactionAuditCreateInternal):
    id: uuid_pkg.UUID
    created_at: datetime
