"""Unit tests for api/v1/conversations.py (Feature Fb): the sidebar list (ordered by activity),
starting a user_started thread, renaming, and posting a user turn (persist + publish + enqueue the
reply job, auto-title on the first message, ownership 403)."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Request, Response
from uuid6 import uuid7

from src.app.api.v1.conversations import (
    NEW_CONVERSATION_TITLE,
    patch_conversation,
    read_conversations,
    write_conversation,
    write_conversation_message,
)
from src.app.core.exceptions.http_exceptions import BadRequestException, ForbiddenException, NotFoundException
from src.app.schemas.conversation import ConversationCreate, ConversationUpdate
from src.app.schemas.message import ChatMessageCreate

MODULE = "src.app.api.v1.conversations"


def _request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/api/v1/conversations", "headers": []})


def _conversation(user_id, **overrides) -> dict:
    return {
        "id": uuid7(),
        "user_id": user_id,
        "kind": "user_started",
        "title": NEW_CONVERSATION_TITLE,
        "last_activity_at": datetime.now(UTC),
    } | overrides


class TestReadConversations:
    @pytest.mark.asyncio
    async def test_orders_by_last_activity_desc(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.get_multi = AsyncMock(return_value={"data": [], "total_count": 0})
            await read_conversations(_request(), Response(), current_user_dict, mock_db, page=1, items_per_page=20)
        kwargs = crud.get_multi.call_args.kwargs
        assert kwargs["sort_columns"] == ["last_activity_at", "id"]
        assert kwargs["sort_orders"] == ["desc", "desc"]
        assert kwargs["user_id"] == current_user_dict["id"]


class TestWriteConversation:
    @pytest.mark.asyncio
    async def test_creates_user_started_with_given_title(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.create = AsyncMock(return_value={"id": uuid7(), "title": "Trip plan"})
            await write_conversation(ConversationCreate(title="Trip plan"), current_user_dict, mock_db)
        obj = crud.create.call_args.kwargs["object"]
        assert obj.kind == "user_started" and obj.title == "Trip plan"

    @pytest.mark.asyncio
    async def test_blank_title_defaults_to_placeholder(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.create = AsyncMock(return_value={"id": uuid7()})
            await write_conversation(ConversationCreate(), current_user_dict, mock_db)
        assert crud.create.call_args.kwargs["object"].title == NEW_CONVERSATION_TITLE


class TestPatchConversation:
    @pytest.mark.asyncio
    async def test_renames_owned_conversation(self, mock_db, current_user_dict):
        conversation = _conversation(current_user_dict["id"])
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.get = AsyncMock(return_value=conversation)
            crud.update = AsyncMock(return_value=conversation | {"title": "Renamed"})
            result = await patch_conversation(
                conversation["id"], ConversationUpdate(title="Renamed"), current_user_dict, mock_db
            )
        assert crud.update.call_args.kwargs["object"] == {"title": "Renamed"}
        assert result["title"] == "Renamed"

    @pytest.mark.asyncio
    async def test_missing_title_is_400(self, mock_db, current_user_dict):
        conversation = _conversation(current_user_dict["id"])
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.get = AsyncMock(return_value=conversation)
            with pytest.raises(BadRequestException):
                await patch_conversation(conversation["id"], ConversationUpdate(), current_user_dict, mock_db)

    @pytest.mark.asyncio
    async def test_other_users_conversation_is_403(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.get = AsyncMock(return_value=_conversation(uuid7()))
            with pytest.raises(ForbiddenException):
                await patch_conversation(uuid7(), ConversationUpdate(title="x"), current_user_dict, mock_db)

    @pytest.mark.asyncio
    async def test_missing_conversation_is_404(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_conversations") as crud:
            crud.get = AsyncMock(return_value=None)
            with pytest.raises(NotFoundException):
                await patch_conversation(uuid7(), ConversationUpdate(title="x"), current_user_dict, mock_db)


class TestWriteConversationMessage:
    async def _post(self, mock_db, current_user_dict, conversation, content="Plan my week"):
        message = {"id": uuid7(), "seq": 1, "role": "user", "channel": "in_app", "content": content}
        with (
            patch(f"{MODULE}.crud_conversations") as convs,
            patch(f"{MODULE}.crud_messages") as msgs,
            patch(f"{MODULE}.on_user_sent", new=AsyncMock()) as on_sent,
            patch(f"{MODULE}.publish_message", new=AsyncMock()) as publish,
            patch(f"{MODULE}.cache"),  # cache.client is a truthy mock → publish path taken
            patch(f"{MODULE}.queue") as q,
        ):
            convs.get = AsyncMock(return_value=conversation)
            convs.update = AsyncMock()
            msgs.create = AsyncMock(return_value=message)
            q.pool = AsyncMock()
            result = await write_conversation_message(
                conversation["id"], ChatMessageCreate(content=content), current_user_dict, mock_db
            )
        return result, message, convs, msgs, on_sent, publish, q

    @pytest.mark.asyncio
    async def test_persists_publishes_and_enqueues_the_reply(self, mock_db, current_user_dict):
        conversation = _conversation(current_user_dict["id"], title="Existing")
        result, message, _, msgs, on_sent, publish, q = await self._post(mock_db, current_user_dict, conversation)
        stored = msgs.create.call_args.kwargs["object"]
        assert stored.role == "user" and stored.channel == "in_app" and stored.type == "text"
        on_sent.assert_awaited_once()
        publish.assert_awaited_once()
        assert publish.call_args.args[2] is message
        reply, extraction = q.pool.enqueue_job.await_args_list
        assert reply.args == ("run_chat_reply", str(current_user_dict["id"]), str(conversation["id"]))
        # the in-app chat arms the same idle extraction timer Telegram does
        assert extraction.args == ("run_conversation_extraction", str(conversation["id"]))
        assert extraction.kwargs == {"_job_id": f"extract:{conversation['id']}", "_defer_by": 300}
        assert result is message

    @pytest.mark.asyncio
    async def test_first_message_auto_titles_an_untitled_thread(self, mock_db, current_user_dict):
        conversation = _conversation(current_user_dict["id"], title=NEW_CONVERSATION_TITLE)
        _, _, convs, *_ = await self._post(mock_db, current_user_dict, conversation, content="Book the dentist")
        assert convs.update.call_args.kwargs["object"] == {"title": "Book the dentist"}

    @pytest.mark.asyncio
    async def test_named_thread_keeps_its_title(self, mock_db, current_user_dict):
        conversation = _conversation(current_user_dict["id"], title="My plan")
        _, _, convs, *_ = await self._post(mock_db, current_user_dict, conversation)
        convs.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_other_users_conversation_is_403(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_conversations") as convs:
            convs.get = AsyncMock(return_value=_conversation(uuid7()))
            with pytest.raises(ForbiddenException):
                await write_conversation_message(uuid7(), ChatMessageCreate(content="hi"), current_user_dict, mock_db)


class TestChatMessageCreate:
    @pytest.mark.parametrize("body", [{}, {"content": ""}, {"content": "x" * 4001}, {"content": "hi", "extra": 1}])
    def test_rejects_invalid(self, body):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            ChatMessageCreate(**body)
