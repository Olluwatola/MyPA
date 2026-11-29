import uuid as uuid_pkg
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ToolGrantCreateInternal(BaseModel):
    user_id: uuid_pkg.UUID
    tool_name: str


class ToolGrantUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolGrantDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolGrantRead(BaseModel):
    id: uuid_pkg.UUID
    user_id: uuid_pkg.UUID
    tool_name: str
    created_at: datetime
