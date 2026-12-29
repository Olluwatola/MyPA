"""The Notion list tools (1.23), on the real database: the chat-scoped lookup and the three answers."""

import uuid as uuid_pkg
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.app.core.config import settings
from src.app.core.llm.agent import ToolActionFailed
from src.app.core.llm.agent_notion_tools import _read_notion_clarification, _settle_notion_block
from src.app.core.llm.agent_tools import current_turn_origin
from src.app.core.notion.clarification import pending_blocks
from src.app.models.conversation import Conversation
from src.app.models.notion_block_sync import NotionBlockSync
from src.app.models.user import User
from src.app.schemas.item_origin import ItemOrigin

MODULE = "src.app.core.llm.agent_notion_tools"


@pytest_asyncio.fixture
async def sessions():
    engine = create_async_engine(settings.POSTGRES_ASYNC_PREFIX + settings.POSTGRES_URI, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def lists(sessions):
    """One user, two posted lists of two blocks each."""
    async with sessions() as db:
        user = User(first_name="T", email=f"notion-{uuid_pkg.uuid4().hex}@x.test")
        db.add(user)
        await db.flush()
        chats = []
        for _ in range(2):
            await db.commit()  # now() is fixed per transaction: each list needs its own time
            chat = Conversation(user_id=user.id, kind="clarification", title="q")
            db.add(chat)
            await db.flush()
            await db.refresh(chat)
            chats.append(chat)
            for number in (1, 2):
                db.add(
                    NotionBlockSync(
                        user_id=user.id, notion_block_id=f"{chat.id}-{number}", notion_page_id="p",
                        last_edited_time=datetime.now(UTC), content_fingerprint=1,
                        clarification_requested_at=chat.created_at + timedelta(microseconds=number),
                    )
                )
        await db.commit()
        ids = (user.id, chats[0].id, chats[1].id)
    yield ids
    current_turn_origin.set(None)
    async with sessions() as db:
        await db.execute(delete(User).where(User.id == ids[0]))
        await db.commit()


def _answering(chat_id):
    current_turn_origin.set(ItemOrigin(kind="chat_agent", ref=str(chat_id), message_id=uuid_pkg.uuid4()))


async def _numbers(db, user_id, chat_id):
    return [p["number"] for p in await pending_blocks(db, user_id, chat_id)]


class TestSettleNotionBlock:
    @pytest.mark.asyncio
    async def test_settles_only_this_chats_line_and_numbers_hold(self, sessions, lists):
        user_id, first, second = lists
        _answering(second)
        async with sessions() as db:
            assert "Skipped line 1" in await _settle_notion_block(db, user_id, {"number": 1, "action": "skip"})
            assert await _numbers(db, user_id, second) == [2]
            assert await _numbers(db, user_id, first) == [1, 2]
            with pytest.raises(ToolActionFailed, match="already settled"):
                await _settle_notion_block(db, user_id, {"number": 1, "action": "skip"})

    @pytest.mark.asyncio
    async def test_goal_and_task(self, sessions, lists):
        user_id, first, _ = lists
        _answering(first)
        goal_id = uuid_pkg.uuid4()
        with (
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[{"id": goal_id, "title": "Redis"}])),
            patch(f"{MODULE}.persist_notion_block_outcome", new=AsyncMock()) as persist,
            patch(f"{MODULE}._notion_token", new=AsyncMock(return_value="tok")),
            patch(f"{MODULE}.get_block", new=AsyncMock(return_value=SimpleNamespace(plain_text="Buy flowers"))),
        ):
            async with sessions() as db:
                await _settle_notion_block(db, user_id, {"number": 1, "action": "goal", "goal_query": "redis"})
                assert persist.call_args.args[5][0].item_id == goal_id
                await _settle_notion_block(db, user_id, {"number": "2", "action": "task"})
                action = persist.call_args.args[5][0]
                assert (action.kind, action.item_type, action.title) == ("create", "task", "Buy flowers")
                assert await _numbers(db, user_id, first) == []

    @pytest.mark.asyncio
    async def test_reads_every_open_line_and_fails_outside_a_list(self, sessions, lists):
        user_id, first, _ = lists
        page = [SimpleNamespace(id=f"{first}-{n}", plain_text=f"line {n} words") for n in (1, 2)]
        async with sessions() as db:
            with pytest.raises(ToolActionFailed, match="no Notion line"):
                await _read_notion_clarification(db, user_id, {})
            _answering(first)
            with (
                patch(f"{MODULE}._notion_token", new=AsyncMock(return_value="tok")),
                patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=page)),
                patch(f"{MODULE}.log_reads", new=AsyncMock()) as reads,
            ):
                out = await _read_notion_clarification(db, user_id, {})
        assert "Line 1: line 1 words" in out and "Line 2: line 2 words" in out
        assert len(reads.call_args.args[3]) == 2
