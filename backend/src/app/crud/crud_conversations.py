from fastcrud import FastCRUD

from ..models.conversation import Conversation
from ..schemas.conversation import (
    ConversationCreateInternal,
    ConversationDelete,
    ConversationRead,
    ConversationUpdate,
    ConversationUpdateInternal,
)

# Every read is scoped by `user_id`. Not soft-deletable in Phase 1 (deletion is Phase 2).
CRUDConversation = FastCRUD[
    Conversation,
    ConversationCreateInternal,
    ConversationUpdate,
    ConversationUpdateInternal,
    ConversationDelete,
    ConversationRead,
]
crud_conversations = CRUDConversation(Conversation)
