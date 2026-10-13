from fastcrud import FastCRUD

from ..models.feed_message import FeedMessage
from ..schemas.feed_message import (
    FeedMessageCreateInternal,
    FeedMessageDelete,
    FeedMessageRead,
    FeedMessageUpdate,
    FeedMessageUpdateInternal,
)

# Not soft-deletable. Every read is scoped by `user_id`. Answering a message goes through
# core/feed/resolution.py (one atomic conditional UPDATE), never `.update()`.
CRUDFeedMessage = FastCRUD[
    FeedMessage,
    FeedMessageCreateInternal,
    FeedMessageUpdate,
    FeedMessageUpdateInternal,
    FeedMessageDelete,
    FeedMessageRead,
]
crud_feed_messages = CRUDFeedMessage(FeedMessage)
