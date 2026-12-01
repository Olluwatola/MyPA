import uuid as uuid_pkg
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

AgentRunStatus = Literal["running", "awaiting_confirmation", "awaiting_answer", "done"]


class AgentRunCreateInternal(BaseModel):
    user_id: uuid_pkg.UUID
    conversation_id: uuid_pkg.UUID
    status: AgentRunStatus
    state: dict[str, Any]


class AgentRunUpdate(BaseModel):
    """Internal-only — a resume moves the row through its statuses and may re-persist `state`
    when it suspends again. Passed as a plain dict to `.update()`."""

    model_config = ConfigDict(extra="forbid")

    status: AgentRunStatus | None = None
    state: dict[str, Any] | None = None


class AgentRunDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentRunRead(BaseModel):
    id: uuid_pkg.UUID
    user_id: uuid_pkg.UUID
    conversation_id: uuid_pkg.UUID
    status: AgentRunStatus
    state: dict[str, Any]
    created_at: datetime
