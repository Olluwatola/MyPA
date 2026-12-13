import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class AiDecisionLogCreateInternal(BaseModel):
    user_id: uuid_pkg.UUID
    conversation_id: uuid_pkg.UUID | None = None  # None for engines with no conversation (1.10.10)
    prompt_version: str
    steps: int
    verified: bool
    tools: list[dict[str, Any]]
    route: str | None = None


class AiDecisionLogUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AiDecisionLogDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AiDecisionLogRead(BaseModel):
    id: uuid_pkg.UUID
    user_id: uuid_pkg.UUID
    conversation_id: uuid_pkg.UUID | None
    prompt_version: str
    steps: int
    verified: bool
    tools: list[dict[str, Any]]
    route: str | None
    created_at: datetime
