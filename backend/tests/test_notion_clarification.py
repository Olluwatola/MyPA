"""Unit tests for the Notion clarification escalation (core/notion/clarification.py) after fold
#6: an insufficient-context block opens a dedicated `clarification` conversation and asks there,
instead of a one-shot question with goal quick-pick buttons. The old one-shot resolver and the
`notion_goal:` callback are gone."""

from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

CLARIFICATION_MODULE = "src.app.core.notion.clarification"


class TestEscalateInsufficientContext:
    @pytest.mark.asyncio
    async def test_no_telegram_link_only_persists_the_flag(self, mock_db):
        from src.app.core.notion.clarification import escalate_insufficient_context

        with (
            patch(f"{CLARIFICATION_MODULE}.crud_notion_block_sync") as mock_sync,
            patch(f"{CLARIFICATION_MODULE}.crud_telegram_link") as mock_link,
            patch(f"{CLARIFICATION_MODULE}.crud_conversations") as mock_conv,
        ):
            mock_sync.update = AsyncMock()
            mock_link.get = AsyncMock(return_value=None)
            mock_conv.create = AsyncMock()
            redis = AsyncMock()

            await escalate_insufficient_context(mock_db, redis, uuid7(), uuid7(), "some block summary")

        mock_sync.update.assert_awaited_once()  # the "already asked" guard is set regardless
        mock_conv.create.assert_not_awaited()
        redis.enqueue_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_linked_opens_a_clarification_conversation_and_asks_there(self, mock_db):
        from src.app.core.notion.clarification import escalate_insufficient_context

        conv_id, link_id = uuid7(), uuid7()
        with (
            patch(f"{CLARIFICATION_MODULE}.crud_notion_block_sync") as mock_sync,
            patch(f"{CLARIFICATION_MODULE}.crud_telegram_link") as mock_link,
            patch(f"{CLARIFICATION_MODULE}.crud_conversations") as mock_conv,
            patch(f"{CLARIFICATION_MODULE}.crud_messages") as mock_msgs,
            patch(f"{CLARIFICATION_MODULE}.on_conversation_selected", new=AsyncMock()) as mock_select,
        ):
            mock_sync.update = AsyncMock()
            mock_link.get = AsyncMock(return_value={"id": link_id, "telegram_chat_id": 42})
            mock_conv.create = AsyncMock(return_value={"id": conv_id})
            mock_msgs.create = AsyncMock()
            redis = AsyncMock()

            await escalate_insufficient_context(mock_db, redis, uuid7(), uuid7(), "ship the redesign")

        # a dedicated clarification conversation is created, the question posted in it, and it's
        # made the active head so the reply routes there
        assert mock_conv.create.call_args.kwargs["object"].kind == "clarification"
        question_msg = mock_msgs.create.call_args.kwargs["object"]
        assert question_msg.role == "assistant" and question_msg.conversation_id == conv_id
        mock_select.assert_awaited_once_with(mock_db, link_id, conv_id)
        args = redis.enqueue_job.call_args.args
        assert args[0] == "send_telegram_message" and args[1] == 42
        assert "ship the redesign" in args[2]
