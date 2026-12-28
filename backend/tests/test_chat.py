"""Unit tests for core/llm/chat.py: the intake router sends simple turns to the one-shot
reply and complex turns to the agent, a briefing awaiting a pick still runs intake (with a
pick hint), and the agent branch assembles context + runs the ReAct loop with the read tools."""

from datetime import time
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.app.core.config import settings
from src.app.core.llm import chat
from src.app.core.llm.agent import DEFAULT_MAX_STEPS, AgentResult, AgentSuspended
from src.app.core.llm.chat import AgentPlan, IntakeRoute, _run_agent_reply, classify_intake, generate_chat_reply
from src.app.core.llm.context import AssembledHistory
from src.app.core.llm.conversation import ConversationReply

MODULE = "src.app.core.llm.chat"

AWAITING = {"resolved_at": None, "options": [{"id": "1"}]}
RESOLVED = {"resolved_at": "2026-11-28", "options": [{"id": "1"}]}


USER = {
    "first_name": "Tola", "timezone": "UTC", "awake_start": time(7), "awake_end": time(22), "work_start": time(9),
    "work_end": time(17), "work_days": [0, 1, 2, 3, 4],
}
TURN = {"id": "m0", "content": "add milk", "channel": "in_app"}


class TestClassifyIntake:
    @pytest.mark.asyncio
    async def test_returns_the_models_route(self):
        with (
            patch(f"{MODULE}.service.llm_service", MagicMock()),
            patch(f"{MODULE}.run_with_validation_retry", new=AsyncMock(return_value=IntakeRoute(route="agent"))) as run,
        ):
            route = await classify_intake("what are my tasks?", uuid4())

        assert route == "agent"
        assert run.call_args.kwargs["tier"] == "low"
        assert all(m.content != chat.INTAKE_BRIEFING_HINT for m in run.call_args.kwargs["messages"])

    @pytest.mark.asyncio
    async def test_adds_the_briefing_hint_when_a_pick_is_waiting(self):
        with (
            patch(f"{MODULE}.service.llm_service", MagicMock()),
            patch(
                f"{MODULE}.run_with_validation_retry", new=AsyncMock(return_value=IntakeRoute(route="simple"))
            ) as run,
        ):
            await classify_intake("1", uuid4(), briefing_waiting=True)
        assert any(m.content == chat.INTAKE_BRIEFING_HINT for m in run.call_args.kwargs["messages"])

    @pytest.mark.asyncio
    async def test_returns_the_plan_route(self):
        with (
            patch(f"{MODULE}.service.llm_service", MagicMock()),
            patch(f"{MODULE}.run_with_validation_retry", new=AsyncMock(return_value=IntakeRoute(route="plan"))),
        ):
            route = await classify_intake("reorganise my whole week", uuid4())
        assert route == "plan"


class TestPlanSteps:
    @pytest.mark.asyncio
    async def test_plans_at_high_tier_and_drops_blank_steps(self):
        with (
            patch(f"{MODULE}.service.llm_service", MagicMock()),
            patch(
                f"{MODULE}.run_with_validation_retry",
                new=AsyncMock(return_value=AgentPlan(steps=["Check calendar", "  ", "Reschedule task"])),
            ) as run,
        ):
            steps = await chat.plan_steps([chat.LlmMessage(role="user", content="sort my day")], uuid4())
        assert steps == ["Check calendar", "Reschedule task"]
        assert run.call_args.kwargs["tier"] == "high"


HELLO_TURN = {"id": "m1", "content": "hello", "channel": "in_app"}


class TestGenerateChatReplyRouting:
    def _patches(self, *, briefing, route):
        return (
            patch(f"{MODULE}.crud_users.get", new=AsyncMock(return_value=USER)),
            patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=briefing)),
            patch(f"{MODULE}.bind_turn_origin", new=AsyncMock(return_value=HELLO_TURN)),
            patch(f"{MODULE}._intake_history", new=AsyncMock(return_value=([], False))),
            patch(f"{MODULE}.classify_intake", new=AsyncMock(return_value=route)),
            patch(f"{MODULE}.generate_conversation_reply", new=AsyncMock(return_value=ConversationReply(text="oneshot"))),  # noqa: E501
            patch(f"{MODULE}._run_agent_reply", new=AsyncMock(return_value=AgentResult(text="agent answer", steps=1))),
            patch(f"{MODULE}.record_agent_decision", new=AsyncMock()),
            patch(f"{MODULE}.crud_conversations.get", new=AsyncMock(return_value={"kind": "user_started"})),
        )

    @pytest.mark.asyncio
    async def test_awaiting_pick_still_runs_intake_with_the_hint(self, mock_db):
        p = self._patches(briefing=AWAITING, route="simple")
        with p[0], p[1], p[2], p[4] as classify, p[5] as oneshot, p[6] as agent, p[7] as record, p[8], p[3]:
            result = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert result.text == "oneshot"  # a plain pick goes to the one-shot path, which resolves it
        assert classify.await_args.kwargs["briefing_waiting"] is True
        agent.assert_not_awaited()
        oneshot.assert_awaited_once()
        assert record.await_args.kwargs["route"] == "simple"
        assert record.await_args.args[3].steps == 0

    @pytest.mark.asyncio
    async def test_a_non_pick_during_an_awaiting_briefing_reaches_the_agent(self, mock_db):
        p = self._patches(briefing=AWAITING, route="agent")
        with p[0], p[1], p[2], p[4], p[5] as oneshot, p[6] as agent, p[7] as record, p[8], p[3]:
            result = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert result.text == "agent answer"
        agent.assert_awaited_once()
        oneshot.assert_not_awaited()
        assert record.await_args.kwargs["route"] == "agent"

    @pytest.mark.asyncio
    async def test_simple_route_uses_the_one_shot_path(self, mock_db):
        p = self._patches(briefing=None, route="simple")
        with p[0], p[1], p[2], p[4], p[5] as oneshot, p[6] as agent, p[7], p[8], p[3]:
            result = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert result.text == "oneshot"
        agent.assert_not_awaited()
        oneshot.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_agent_route_runs_the_agent_and_passes_briefing_through(self, mock_db):
        p = self._patches(briefing=RESOLVED, route="agent")
        with p[0], p[1], p[2], p[4], p[5] as oneshot, p[6] as agent, p[7] as record, p[8], p[3]:
            result = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert result.text == "agent answer"
        assert result.briefing == RESOLVED
        assert result.briefing_pick is None
        agent.assert_awaited_once()
        assert agent.await_args.kwargs["plan"] is False
        record.assert_awaited_once()  # a completed agent run is logged
        oneshot.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_plan_route_runs_the_agent_with_planning_on(self, mock_db):
        p = self._patches(briefing=None, route="plan")
        with p[0], p[1], p[2], p[4], p[5], p[6] as agent, p[7], p[8], p[3]:
            result = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert result.text == "agent answer"
        assert agent.await_args.kwargs["plan"] is True


class TestGenerateChatReplySuspension:
    @pytest.mark.asyncio
    async def test_a_suspended_write_persists_the_run_and_returns_a_confirm_keyboard(self, mock_db):
        suspended = AgentSuspended(
            tool_name="create_task", arguments={"title": "Milk"}, label="Create task “Milk”?", state={"x": 1}
        )
        run_id = uuid4()
        with (
            patch(f"{MODULE}.crud_conversations.get", new=AsyncMock(return_value={"kind": "user_started"})),
            patch(f"{MODULE}.crud_users.get", new=AsyncMock(return_value=USER)),
            patch(f"{MODULE}.load_todays_briefing", new=AsyncMock(return_value=None)),
            patch(f"{MODULE}.bind_turn_origin", new=AsyncMock(return_value=TURN)),
            patch(f"{MODULE}._intake_history", new=AsyncMock(return_value=([], False))),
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
            result = await _run_agent_reply(mock_db, uuid4(), uuid4(), USER, None, "hello")

        assert result.text == "here's your answer"
        messages = run_agent.call_args.args[2]
        tools = run_agent.call_args.args[3]
        assert messages[0].role == "system"
        assert any("earlier stuff" in (m.content or "") for m in messages)
        assert any("Tola" in (m.content or "") for m in messages)
        assert messages[-1].content == "hello"
        assert [t.definition.name for t in tools] == [t.definition.name for t in chat.AGENT_TOOLS]
        assert run_agent.call_args.kwargs["max_steps"] == DEFAULT_MAX_STEPS


class TestPlanAndExecute:
    def _context_patches(self):
        history = AssembledHistory(summary=None, tail=[{"role": "user", "content": "sort my day"}])
        return (
            patch(f"{MODULE}.crud_conversations.get", new=AsyncMock(return_value={"id": uuid4()})),
            patch(f"{MODULE}.assemble_history", new=AsyncMock(return_value=history)),
            patch(f"{MODULE}.load_preferences", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.search_similar_memories", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.load_tool_grants", new=AsyncMock(return_value=frozenset())),
        )

    @pytest.mark.asyncio
    async def test_a_multi_step_plan_is_injected_and_raises_the_budget(self, mock_db):
        run_agent = AsyncMock(return_value=AgentResult(text="done", steps=3))
        c = self._context_patches()
        with (
            c[0], c[1], c[2], c[3], c[4], c[5],
            patch(f"{MODULE}.plan_steps", new=AsyncMock(return_value=["Check calendar", "Reschedule the task"])),
            patch(f"{MODULE}.run_agent", new=run_agent),
        ):
            await _run_agent_reply(mock_db, uuid4(), uuid4(), USER, None, "sort my day", plan=True)

        messages = run_agent.call_args.args[2]
        assert any("Your plan for this request" in (m.content or "") for m in messages)
        assert run_agent.call_args.kwargs["max_steps"] == settings.CHAT_PLAN_MAX_STEPS

    @pytest.mark.asyncio
    async def test_a_single_step_plan_is_not_injected(self, mock_db):
        run_agent = AsyncMock(return_value=AgentResult(text="done", steps=1))
        c = self._context_patches()
        with (
            c[0], c[1], c[2], c[3], c[4], c[5],
            patch(f"{MODULE}.plan_steps", new=AsyncMock(return_value=["Just do the one thing"])),
            patch(f"{MODULE}.run_agent", new=run_agent),
        ):
            await _run_agent_reply(mock_db, uuid4(), uuid4(), USER, None, "do a thing", plan=True)

        messages = run_agent.call_args.args[2]
        assert not any("Your plan for this request" in (m.content or "") for m in messages)
        assert run_agent.call_args.kwargs["max_steps"] == DEFAULT_MAX_STEPS

    @pytest.mark.asyncio
    async def test_the_agent_route_does_not_plan(self, mock_db):
        run_agent = AsyncMock(return_value=AgentResult(text="done", steps=1))
        c = self._context_patches()
        with (
            c[0], c[1], c[2], c[3], c[4], c[5],
            patch(f"{MODULE}.plan_steps", new=AsyncMock()) as plan,
            patch(f"{MODULE}.run_agent", new=run_agent),
        ):
            await _run_agent_reply(mock_db, uuid4(), uuid4(), USER, None, "one thing", plan=False)

        plan.assert_not_awaited()
        assert run_agent.call_args.kwargs["max_steps"] == DEFAULT_MAX_STEPS


class TestRecordAgentDecision:
    @pytest.mark.asyncio
    async def test_writes_a_metadata_only_row(self, mock_db):
        result = AgentResult(
            text="ok",
            steps=3,
            tool_outcomes=[("search_tasks", True), ("create_task", False)],
            verified=True,
        )
        with patch(f"{MODULE}.crud_ai_decision_logs.create", new=AsyncMock()) as create:
            await chat.record_agent_decision(mock_db, uuid4(), uuid4(), result)

        obj = create.call_args.kwargs["object"]
        assert obj.prompt_version == chat.AGENT_PROMPT_VERSION
        assert obj.steps == 3 and obj.verified is True
        assert obj.tools == [{"tool": "search_tasks", "ok": True}, {"tool": "create_task", "ok": False}]
        assert obj.route is None

    @pytest.mark.asyncio
    async def test_records_the_route(self, mock_db):
        with patch(f"{MODULE}.crud_ai_decision_logs.create", new=AsyncMock()) as create:
            await chat.record_agent_decision(mock_db, uuid4(), uuid4(), AgentResult(text="x", steps=0), route="plan")
        assert create.call_args.kwargs["object"].route == "plan"


class TestClarificationConversation:
    @pytest.mark.asyncio
    async def test_runs_the_agent_with_notion_tools_and_skips_the_router(self, mock_db):
        run_agent = AsyncMock(return_value=AgentResult(text="Linked it.", steps=2))
        history = AssembledHistory(summary=None, tail=[{"role": "user", "content": "it's my redesign goal"}])
        with (
            patch(
                f"{MODULE}.crud_conversations.get",
                new=AsyncMock(return_value={"kind": "clarification", "id": uuid4()}),
            ),
            patch(f"{MODULE}.assemble_history", new=AsyncMock(return_value=history)),
            patch(f"{MODULE}.bind_turn_origin", new=AsyncMock(return_value=None)),
            patch(f"{MODULE}.today_message", new=AsyncMock(return_value=None)),
            patch(f"{MODULE}.get_oldest_pending_clarification", new=AsyncMock(return_value={"notion_page_id": "p1"})),
            patch(f"{MODULE}.load_open_goals", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.load_tool_grants", new=AsyncMock(return_value=frozenset())),
            patch(f"{MODULE}.record_agent_decision", new=AsyncMock()) as record,
            patch(f"{MODULE}.classify_intake", new=AsyncMock()) as classify,
            patch(f"{MODULE}.run_agent", new=run_agent),
        ):
            reply = await generate_chat_reply(mock_db, uuid4(), uuid4())

        assert reply.text == "Linked it."
        classify.assert_not_awaited()  # a clarification conversation always runs the agent
        tool_names = [t.definition.name for t in run_agent.call_args.args[3]]
        assert "read_notion_clarification" in tool_names and "link_notion_block_to_goal" in tool_names
        record.assert_awaited_once()
