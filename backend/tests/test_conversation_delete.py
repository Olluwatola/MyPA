"""Deleting chats (issue 23), against a real database: what goes, what stays, and what the jobs still in
flight do afterwards. Needs the migrations applied. Everything it creates belongs to two throwaway users,
removed at the end."""

import uuid as uuid_pkg
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.app.api.v1.conversations import erase_conversation
from src.app.api.v1.memory import erase_all_memory
from src.app.core.chat.deletion import delete_conversations
from src.app.core.chat.jobs import run_chat_reply
from src.app.core.config import settings
from src.app.core.exceptions.http_exceptions import ForbiddenException
from src.app.core.llm.approvals import answer_confirmation
from src.app.core.memory import extraction_jobs
from src.app.models.agent_run import AgentRun
from src.app.models.ai_decision_log import AiDecisionLog
from src.app.models.briefing_correction import BriefingCorrection
from src.app.models.conversation import Conversation
from src.app.models.goal import Goal
from src.app.models.message import Message
from src.app.models.notion_block_sync import NotionBlockSync
from src.app.models.task import Task
from src.app.models.user import User

Session = async_sessionmaker[AsyncSession]


@pytest_asyncio.fixture
async def sessions() -> AsyncGenerator[Session, None]:
    engine = create_async_engine(settings.POSTGRES_ASYNC_PREFIX + settings.POSTGRES_URI, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _origin(chat: Conversation, kind: str = "conversation") -> dict:
    return {
        "kind": kind, "ref": str(chat.id), "label": chat.title, "url": f"/chat?c={chat.id}",
        "excerpt": "my own words", "message_id": str(uuid_pkg.uuid4()), "occurred_at": "2026-01-02T03:04:05Z",
    }


async def _chat(db: AsyncSession, user: User, kind: str = "user_started") -> Conversation:
    chat = Conversation(user_id=user.id, kind=kind, title="Private words")
    db.add(chat)
    await db.flush()
    run = AgentRun(user_id=user.id, conversation_id=chat.id, status="awaiting_confirmation", state={})
    db.add(run)
    await db.flush()
    db.add(Message(user_id=user.id, conversation_id=chat.id, role="user", type="text", channel="in_app", content="hi"))
    db.add(AiDecisionLog(user_id=user.id, conversation_id=chat.id, prompt_version="t", steps=0, verified=False))
    return chat


@pytest_asyncio.fixture
async def world(sessions: Session) -> AsyncGenerator[dict, None]:
    """Two users. The first has two chats (one a Notion question), tasks and a goal made from them."""
    async with sessions() as db:
        me, other = (User(first_name="T", email=f"delete-{uuid_pkg.uuid4().hex}@x.test") for _ in range(2))
        db.add_all([me, other])
        await db.flush()
        chat, question, theirs = await _chat(db, me), await _chat(db, me, "clarification"), await _chat(db, other)
        await db.refresh(question)
        task = Task(user_id=me.id, title="From chat", source="conversation", origin=_origin(chat))
        gone = Task(user_id=me.id, title="Soft deleted", source="conversation", origin=_origin(chat, "chat_agent"))
        gone.is_deleted = True
        goal = Goal(user_id=me.id, title="From the other chat", source="conversation", origin=_origin(question))
        mail = Task(user_id=me.id, title="Mail", source="email", origin={"kind": "email", "ref": str(chat.id)})
        foreign = Task(user_id=other.id, title="Theirs", source="conversation", origin=_origin(theirs))
        block = NotionBlockSync(
            user_id=me.id, notion_block_id="b", notion_page_id="p", last_edited_time=datetime.now(UTC),
            content_fingerprint=1,
            clarification_requested_at=question.created_at + timedelta(microseconds=7),
        )
        rule = BriefingCorrection(user_id=me.id, text="Lead with deadlines")
        db.add_all([task, gone, goal, mail, foreign, block, rule])
        await db.commit()
        ids = {"me": me.id, "other": other.id}
    yield {
        **ids, "chat": chat, "question": question, "theirs": theirs, "task": task.id, "gone": gone.id,
        "goal": goal.id, "mail": mail.id, "foreign": foreign.id, "block": block.id,
    }
    async with sessions() as db:
        await db.execute(delete(User).where(User.id.in_(list(ids.values()))))
        await db.commit()


async def _count(db: AsyncSession, model: type, user_id: uuid_pkg.UUID) -> int:
    return (await db.execute(select(func.count()).select_from(model).where(model.user_id == user_id))).scalar_one()


async def _origin_of(db: AsyncSession, model: type, item_id: uuid_pkg.UUID) -> dict:
    return (await db.execute(select(model.origin).where(model.id == item_id))).scalar_one()


class TestDeleteOneConversation:
    @pytest.mark.asyncio
    async def test_removes_the_chat_and_its_quotes_and_nothing_else(self, sessions, world):
        chat_id = world["chat"].id
        async with sessions() as db:
            await erase_conversation(chat_id, {"id": world["me"]}, db)

        async with sessions() as db:
            me = world["me"]
            assert [await _count(db, m, me) for m in (Conversation, Message, AgentRun)] == [1, 1, 1]
            assert [await _count(db, m, me) for m in (Task, Goal, BriefingCorrection)] == [3, 1, 1]
            assert await _count(db, Conversation, world["other"]) == 1
            for item in ("task", "gone"):
                assert set(await _origin_of(db, Task, world[item])) == {"kind", "occurred_at"}
            assert "excerpt" in await _origin_of(db, Goal, world["goal"])
            assert "excerpt" in await _origin_of(db, Task, world["foreign"])
            assert (await _origin_of(db, Task, world["mail"]))["ref"] == str(chat_id)
            block = await db.get(NotionBlockSync, world["block"])
            assert block.clarification_requested_at is not None  # its question is still there

            logs = (await db.execute(select(AiDecisionLog).where(AiDecisionLog.user_id == me))).scalars().all()
            assert len(logs) == 3 and sum(log.conversation_id is None for log in logs) == 2
            deletion = next(log for log in logs if log.prompt_version == "user-delete")
            assert deletion.tools[0]["id"] == str(chat_id) and deletion.tools[0]["messages"] == 1

    @pytest.mark.asyncio
    async def test_a_deleted_question_releases_its_notion_block(self, sessions, world):
        async with sessions() as db:
            await delete_conversations(db, world["me"], world["question"].id)
        async with sessions() as db:
            assert (await db.get(NotionBlockSync, world["block"])).clarification_requested_at is None

    @pytest.mark.asyncio
    async def test_someone_elses_chat_is_forbidden(self, sessions, world):
        async with sessions() as db:
            with pytest.raises(ForbiddenException):
                await erase_conversation(world["theirs"].id, {"id": world["me"]}, db)
            assert await _count(db, Conversation, world["other"]) == 1


class TestClearAll:
    @pytest.mark.asyncio
    async def test_removes_every_chat_but_keeps_items_and_rules(self, sessions, world):
        async with sessions() as db:
            result = await erase_all_memory({"id": world["me"]}, db)

        assert result == {"deleted": 0, "conversations": 2}
        async with sessions() as db:
            me = world["me"]
            assert [await _count(db, m, me) for m in (Conversation, Message, AgentRun)] == [0, 0, 0]
            assert [await _count(db, m, me) for m in (Task, Goal, BriefingCorrection)] == [3, 1, 1]
            assert set(await _origin_of(db, Goal, world["goal"])) == {"kind", "occurred_at"}
            assert (await db.get(NotionBlockSync, world["block"])).clarification_requested_at is None
            assert await _count(db, Conversation, world["other"]) == 1


class TestJobsAfterDelete:
    @pytest.mark.asyncio
    async def test_a_queued_reply_does_nothing(self, sessions, world):
        async with sessions() as db:
            await delete_conversations(db, world["me"], world["chat"].id)
        generate = AsyncMock()
        with (
            patch("src.app.core.chat.jobs.local_session", sessions),
            patch("src.app.core.chat.jobs.generate_chat_reply", generate),
        ):
            await run_chat_reply({"redis": Mock()}, str(world["me"]), str(world["chat"].id))
        generate.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_queued_extraction_does_nothing(self, sessions, world):
        async with sessions() as db:
            await delete_conversations(db, world["me"], world["chat"].id)
        extract = AsyncMock()
        with (
            patch.object(extraction_jobs, "local_session", sessions),
            patch.object(extraction_jobs, "_extract_and_advance", extract),
        ):
            await extraction_jobs.run_conversation_extraction({"redis": Mock()}, str(world["chat"].id))
        extract.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_delete_during_extraction_leaves_no_quote(self, sessions, world):
        chat = world["chat"]
        late: list[uuid_pkg.UUID] = []

        async def delete_while_reading(*args: object, **kwargs: object) -> Mock:
            async with sessions() as db:
                await delete_conversations(db, world["me"], chat.id)
                task = Task(user_id=world["me"], title="Late", source="conversation", origin=_origin(chat))
                db.add(task)
                await db.commit()
                late.append(task.id)
            return Mock(judged=False, verdicts={}, superseded_ids=[], audit_counts=Mock(return_value={}))

        row = {"id": chat.id, "user_id": world["me"], "title": chat.title, "extracted_through_seq": None}
        turns = [{"role": "user", "content": "hi", "channel": "in_app", "seq": 1, "id": uuid_pkg.uuid4(), "created_at": datetime.now(UTC)}]
        with patch.object(extraction_jobs, "run_memory_extraction_pipeline", delete_while_reading):
            async with sessions() as db:
                await extraction_jobs._extract_and_advance(db, row, turns)

        async with sessions() as db:
            assert set(await _origin_of(db, Task, late[0])) == {"kind", "occurred_at"}

    @pytest.mark.asyncio
    async def test_an_old_confirmation_button_says_expired(self, sessions, world):
        async with sessions() as db:
            run_id = (
                await db.execute(select(AgentRun.id).where(AgentRun.conversation_id == world["chat"].id))
            ).scalar_one()
            await delete_conversations(db, world["me"], world["chat"].id)
            outcome = await answer_confirmation(
                db, world["me"], run_id, option_id="y", channel="telegram", queue=Mock()
            )
        assert outcome == "expired"
