"""Feature 1.17 slice 2: every create path stamps where a task or goal came from (`origin`), with a
short quote where allowed — never for Notion — and the first source wins on a near-duplicate."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.app.core.integrations.gmail import gmail_message_origin
from src.app.core.integrations.google_calendar import calendar_event_origin
from src.app.core.items.dedup import goal_dedup_spec, task_dedup_spec
from src.app.core.llm import chat
from src.app.core.llm.agent_tools import _create_goal, _create_task, current_turn_origin
from src.app.core.llm.extraction import run_memory_extraction_pipeline
from src.app.core.notion.persistence import NotionPersistenceAction, _create_item
from src.app.schemas.item_origin import ItemOrigin
from src.app.schemas.memory_extraction_record import ExtractedGoal, ExtractedTaskCandidate, MemoryExtractionResult

EXTRACTION = "src.app.core.llm.extraction"


def test_excerpt_is_capped_at_200_chars():
    assert len(ItemOrigin(kind="email", excerpt="x" * 500).excerpt) == 200
    assert ItemOrigin(kind="email", excerpt="   ").excerpt is None


def test_gmail_origin_from_headers():
    message = {
        "id": "m1",
        "threadId": "t1",
        "internalDate": "1764633600000",
        "payload": {
            "headers": [{"name": "Subject", "value": "Your Netflix sign-in"}, {"name": "From", "value": "Netflix"}]
        },
    }
    origin = gmail_message_origin(message)
    assert origin.kind == "email" and origin.ref == "m1"
    assert origin.label == "Your Netflix sign-in — Netflix"
    assert origin.url == "https://mail.google.com/mail/u/0/#all/t1"
    assert origin.occurred_at == datetime(2025, 12, 2, tzinfo=UTC)


def test_calendar_origin_from_event():
    event = {
        "id": "e1",
        "summary": "Dentist",
        "start": {"dateTime": "2026-12-14T09:00:00+00:00"},
        "htmlLink": "https://cal/e1",
    }
    origin = calendar_event_origin(event)
    assert (origin.kind, origin.ref, origin.label, origin.url) == ("calendar", "e1", "Dentist", "https://cal/e1")
    assert origin.occurred_at == datetime(2026, 12, 14, 9, tzinfo=UTC)
    assert calendar_event_origin({"id": "e2", "start": {"date": "2026-12-14"}}).occurred_at is not None


def test_origin_is_never_a_dedup_fillable_field():
    """Fill-blanks never overwrites an existing origin: the first source wins."""
    assert "origin" not in task_dedup_spec().fillable_fields
    assert "origin" not in goal_dedup_spec().fillable_fields


async def _run_pipeline(mock_db, source_type, origin):
    result = MemoryExtractionResult(
        summary="s",
        tasks=[ExtractedTaskCandidate(title="Fix Netflix", confidence=0.9, evidence="please update your payment")],
        goals=[ExtractedGoal(title="Save money", confidence=0.9, evidence="I want to save")],
    )
    with (
        patch(f"{EXTRACTION}.crud_users.get", new=AsyncMock(return_value=None)),
        patch(f"{EXTRACTION}.search_similar_memories", new=AsyncMock(return_value=[])),
        patch(f"{EXTRACTION}.load_open_goals", new=AsyncMock(return_value=[])),
        patch(f"{EXTRACTION}.call_extraction_llm", new=AsyncMock(return_value=result)),
        patch(
            f"{EXTRACTION}.crud_memory_extraction_records.create", new=AsyncMock(return_value={"id": uuid4()})
        ) as rec,
        patch(f"{EXTRACTION}.embed_text", new=AsyncMock(return_value=[0.0])),
        patch(f"{EXTRACTION}.crud_embeddings.create", new=AsyncMock()),
        patch(f"{EXTRACTION}.resolve_candidates", new=AsyncMock(side_effect=lambda db, spec, uid, c: c)),
        patch(f"{EXTRACTION}.crud_goals.create", new=AsyncMock()) as goals,
        patch(f"{EXTRACTION}.crud_tasks.create", new=AsyncMock()) as tasks,
    ):
        await run_memory_extraction_pipeline(mock_db, uuid4(), source_type, None, "content", origin=origin)
    return rec, goals, tasks


class TestExtractionPipelineOrigin:
    @pytest.mark.asyncio
    async def test_each_created_item_gets_the_source_plus_its_own_quote(self, mock_db):
        _, goals, tasks = await _run_pipeline(mock_db, "email", ItemOrigin(kind="email", ref="m1", label="Subj"))
        task_origin = tasks.call_args.kwargs["object"].origin
        assert task_origin == {
            "kind": "email",
            "ref": "m1",
            "label": "Subj",
            "excerpt": "please update your payment",
            "confidence": 0.9,
        }
        assert goals.call_args.kwargs["object"].origin["excerpt"] == "I want to save"

    @pytest.mark.asyncio
    async def test_no_origin_leaves_items_unstamped(self, mock_db):
        _, _, tasks = await _run_pipeline(mock_db, "email", None)
        assert tasks.call_args.kwargs["object"].origin is None

    @pytest.mark.asyncio
    async def test_notion_content_never_keeps_a_quote(self, mock_db):
        rec, _, _ = await _run_pipeline(mock_db, "notion", None)
        assert all(t.evidence is None for t in rec.call_args.kwargs["object"].tasks)


@pytest.mark.asyncio
async def test_notion_create_stamps_block_and_never_an_excerpt(mock_db):
    action = NotionPersistenceAction(kind="create", item_type="task", title="Ship it", confidence=0.9)
    with (
        patch(
            "src.app.core.notion.persistence.crud_tasks.create", new=AsyncMock(return_value=SimpleNamespace(id=uuid4()))
        ) as c,
        patch("src.app.core.notion.persistence.crud_notion_block_link.create", new=AsyncMock()),
    ):
        await _create_item(mock_db, uuid4(), "blk-1", "page-1", uuid4(), action)
    origin = c.call_args.kwargs["object"].origin
    assert origin == {"kind": "notion", "ref": "blk-1", "url": "https://www.notion.so/page1#blk1", "confidence": 0.9}


class TestAgentCreateOrigin:
    @pytest.mark.asyncio
    async def test_create_task_and_goal_record_the_triggering_turn(self, mock_db):
        conv, msg = uuid4(), uuid4()
        token = current_turn_origin.set(
            ItemOrigin(kind="chat_agent", ref=str(conv), excerpt="add fix netflix", message_id=msg)
        )
        try:
            with (
                patch(
                    "src.app.core.llm.agent_tools.crud_tasks.create", new=AsyncMock(return_value={"title": "x"})
                ) as t,
                patch(
                    "src.app.core.llm.agent_tools.crud_goals.create", new=AsyncMock(return_value={"title": "y"})
                ) as g,
                patch("src.app.core.llm.agent_tools.mark_handled", new=AsyncMock()),
            ):
                await _create_task(mock_db, uuid4(), {"title": "Fix Netflix"})
                await _create_goal(mock_db, uuid4(), {"title": "Save"})
        finally:
            current_turn_origin.reset(token)
        for create in (t, g):
            origin = create.call_args.kwargs["object"].origin
            assert origin["kind"] == "chat_agent" and origin["ref"] == str(conv) and origin["message_id"] == str(msg)

    @pytest.mark.asyncio
    async def test_bind_turn_origin_uses_the_latest_user_turn(self, mock_db):
        conv, msg = uuid4(), uuid4()
        turn = {"id": msg, "content": "where did that come from?", "created_at": datetime(2026, 12, 13, tzinfo=UTC)}
        with (
            patch(f"{chat.__name__}.crud_conversations.get", new=AsyncMock(return_value={"title": "Today"})),
            patch(f"{chat.__name__}.crud_messages.get_multi", new=AsyncMock(return_value={"data": [turn]})) as msgs,
        ):
            assert await chat.bind_turn_origin(mock_db, uuid4(), conv) == turn
            origin = current_turn_origin.get()
        assert msgs.call_args.kwargs["role"] == "user"
        assert origin == ItemOrigin(
            kind="chat_agent",
            ref=str(conv),
            label="Today",
            occurred_at=turn["created_at"],
            url=f"/chat?c={conv}",
            excerpt="where did that come from?",
            message_id=msg,
        )
        current_turn_origin.set(None)
