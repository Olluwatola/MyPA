import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class AiDecisionLogCreateInternal(BaseModel):
    user_id: uuid_pkg.UUID
    conversation_id: uuid_pkg.UUID
    prompt_version: str
    steps: int
    verified: bool
    tools: list[dict[str, Any]]


class AiDecisionLogUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AiDecisionLogDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AiDecisionLogRead(BaseModel):
    id: uuid_pkg.UUID
    user_id: uuid_pkg.UUID
    conversation_id: uuid_pkg.UUID
    prompt_version: str
    steps: int
    verified: bool
    tools: list[dict[str, Any]]
    created_at: datetime
