import uuid as uuid_pkg
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class BriefingCorrectionCreateInternal(BaseModel):
    """Captured internally from a briefing reply classified as a correction (§2b), never posted
    directly by a client."""

    user_id: uuid_pkg.UUID
    text: str


class BriefingCorrectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invalidated_at: datetime | None = None


class BriefingCorrectionDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BriefingCorrectionRead(BaseModel):
    id: uuid_pkg.UUID
    user_id: uuid_pkg.UUID
    text: str
    invalidated_at: datetime | None
    created_at: datetime
