from fastcrud import FastCRUD

from ..models.message import Message
from ..schemas.message import (
    MessageCreateInternal,
    MessageDelete,
    MessageRead,
    MessageUpdate,
    MessageUpdateInternal,
)

# Every read is scoped by `user_id` (and usually `conversation_id`). Not soft-deletable in Phase 1.
# Answering a message goes through core/feed/resolution.py (one atomic conditional UPDATE), never
# `.update()`.
CRUDMessage = FastCRUD[
    Message,
    MessageCreateInternal,
    MessageUpdate,
    MessageUpdateInternal,
    MessageDelete,
    MessageRead,
]
crud_messages = CRUDMessage(Message)
