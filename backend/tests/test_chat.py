"""Unit tests for core/llm/chat.py: the intake router sends simple turns to the one-shot
reply and complex turns to the agent, a briefing awaiting a pick always takes the one-shot
path, and the agent branch assembles context + runs the ReAct loop with the read tools."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.app.core.llm import chat
from src.app.core.llm.agent import AgentResult, AgentSuspended
from src.app.core.llm.chat import IntakeRoute, _run_agent_reply, classify_intake, generate_chat_reply
from src.app.core.llm.context import AssembledHistory
from src.app.core.llm.conversation import ConversationReply

MODULE = "src.app.core.llm.chat"

AWAITING = {"resolved_at": None, "options": [{"id": "1"}]}
RESOLVED = {"resolved_at": "2026-11-28", "options": [{"id": "1"}]}


class TestClassifyIntake:
    @pytest.mark.asyncio
    async def test_returns_the_models_route(self):
        with (
            patch(f"{MODULE}.service.llm_service", MagicMock()),
            patch(f"{MODULE}.run_with_validation_retry", new=AsyncMock(return_value=IntakeRoute(route="agent"))) as run,
        ):
            route = await classify_intake("what are my tasks?")

        assert route == "agent"
        assert run.call_args.kwargs["tier"] == "low"


class TestGenerateChatReplyRouting:
    def _patches(self, *, briefing, route):
        return (
            patch(f"{MODULE}.crud_users.get", new=AsyncMock(return_value={"first_name": "Tola"})),
            patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=briefing)),
            patch(f"{MODULE}._latest_user_text", new=AsyncMock(return_value="hello")),
            patch(f"{MODULE}.classify_intake", new=AsyncMock(return_value=route)),
            patch(f"{MODULE}.generate_conversation_reply", new=AsyncMock(return_value=ConversationReply(text="oneshot"))),  # noqa: E501
            patch(f"{MODULE}._run_agent_reply", new=AsyncMock(return_value=AgentResult(text="agent answer", steps=1))),
        )

    @pytest.mark.asyncio
    async def test_awaiting_pick_forces_the_one_shot_path(self, mock_db):
        p = self._patches(briefing=AWAITING, route="agent")
        with p[0], p[1], p[2], p[3] as classify, p[4] as oneshot, p[5] as agent:
            result = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert result.text == "oneshot"
        classify.assert_not_awaited()
        agent.assert_not_awaited()
        oneshot.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_simple_route_uses_the_one_shot_path(self, mock_db):
        p = self._patches(briefing=None, route="simple")
        with p[0], p[1], p[2], p[3], p[4] as oneshot, p[5] as agent:
            result = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert result.text == "oneshot"
        agent.assert_not_awaited()
        oneshot.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_agent_route_runs_the_agent_and_passes_briefing_through(self, mock_db):
        p = self._patches(briefing=RESOLVED, route="agent")
        with p[0], p[1], p[2], p[3], p[4] as oneshot, p[5] as agent:
            result = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert result.text == "agent answer"
        assert result.briefing == RESOLVED
        assert result.briefing_pick is None
        agent.assert_awaited_once()
        oneshot.assert_not_awaited()


class TestGenerateChatReplySuspension:
    @pytest.mark.asyncio
    async def test_a_suspended_write_persists_the_run_and_returns_a_confirm_keyboard(self, mock_db):
        suspended = AgentSuspended(
            tool_name="create_task", arguments={"title": "Milk"}, label="Create task “Milk”?", state={"x": 1}
        )
        run_id = uuid4()
        with (
            patch(f"{MODULE}.crud_users.get", new=AsyncMock(return_value={"first_name": "Tola"})),
            patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=None)),
            patch(f"{MODULE}._latest_user_text", new=AsyncMock(return_value="add milk")),
            patch(f"{MODULE}.classify_intake", new=AsyncMock(return_value="agent")),
            patch(f"{MODULE}._run_agent_reply", new=AsyncMock(return_value=suspended)),
            patch(f"{MODULE}.crud_agent_runs.create", new=AsyncMock(return_value={"id": run_id})) as create,
        ):
            reply = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert reply.text == "Create task “Milk”?"
        assert create.call_args.kwargs["object"].status == "awaiting_confirmation"
        assert create.call_args.kwargs["object"].state == {"x": 1}
        assert reply.reply_markup is not None
        assert reply.reply_markup["inline_keyboard"][0][0]["callback_data"] == f"agr:{run_id}:y"


class TestRunAgentReply:
    @pytest.mark.asyncio
    async def test_assembles_context_and_runs_the_tool_loop(self, mock_db):
        history = AssembledHistory(summary="earlier stuff", tail=[{"role": "user", "content": "hello"}])
        run_agent = AsyncMock(return_value=AgentResult(text="here's your answer", steps=2))

        with (
            patch(f"{MODULE}.crud_conversations.get", new=AsyncMock(return_value={"id": uuid4()})),
            patch(f"{MODULE}.assemble_history", new=AsyncMock(return_value=history)),
            patch(f"{MODULE}.load_preferences", new=AsyncMock(return_value=["mornings"])),
            patch(f"{MODULE}.search_similar_memories", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.load_tool_grants", new=AsyncMock(return_value=frozenset())),
            patch(f"{MODULE}.run_agent", new=run_agent),
        ):
            result = await _run_agent_reply(mock_db, uuid4(), uuid4(), {"first_name": "Tola"}, None, "hello")

        assert result.text == "here's your answer"
        messages = run_agent.call_args.args[2]
        tools = run_agent.call_args.args[3]
        assert messages[0].role == "system"
        assert any("earlier stuff" in (m.content or "") for m in messages)
        assert any("Tola" in (m.content or "") for m in messages)
        assert messages[-1].content == "hello"
        assert [t.definition.name for t in tools] == [t.definition.name for t in chat.AGENT_TOOLS]
