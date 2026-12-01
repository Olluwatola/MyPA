"""Unit tests for the manual-create background horizon guess (engine #10, 1.10.13): the
`target_date` short-circuit (no model call), the horizon-matrix gatherer, the `medium`-tier LLM
call (core/llm/goal_horizon_guess.py) and the ARQ job (core/goals/jobs.py) — it only fills a
horizon that is still empty, never one the user set meanwhile, and leaves it empty on failure."""

from datetime import date
from unittest.mock import AsyncMock, patch

import pytest
from arq import Retry
from sqlalchemy.exc import NoResultFound
from uuid6 import uuid7

from src.app.core.goals.horizon_inputs import GoalHorizonInputs, gather_goal_horizon_inputs, render_horizon_matrix
from src.app.core.goals.jobs import GOAL_HORIZON_GUESS_MAX_TRIES, guess_goal_horizon
from src.app.core.llm import service as llm_service_module
from src.app.core.llm.goal_horizon_guess import call_goal_horizon_guess_llm, horizon_from_target_date
from src.app.core.llm.provider import LlmCompletionResult, LlmUsage
from src.app.core.llm.service import LlmService
from src.app.core.worker import WorkerSettings
from src.app.schemas.goal import GoalHorizonGuess

JOB_MODULE = "src.app.core.goals.jobs"
INPUTS_MODULE = "src.app.core.goals.horizon_inputs"


def _goal(**overrides) -> dict:
    # No target_date by default → reaches the LLM path; dated-goal tests pass target_date in.
    return {
        "id": uuid7(),
        "user_id": uuid7(),
        "title": "Learn to cook well",
        "description": None,
        "target_date": None,
        "horizon": None,
    } | overrides


class TestHorizonFromTargetDate:
    """The short-circuit boundaries (GOAL_HORIZON_SHORT_TERM_MONTHS = 4)."""

    TODAY = date(2026, 12, 1)

    @pytest.mark.parametrize(
        "target, expected",
        [
            (date(2027, 1, 1), "short_term"),  # 1 month out
            (date(2027, 3, 15), "short_term"),  # 3 months out
            (date(2027, 4, 1), "long_term"),  # exactly 4 months → long_term (boundary)
            (date(2028, 1, 1), "long_term"),  # over a year
            (date(2026, 6, 1), "short_term"),  # already overdue → short_term
        ],
    )
    def test_boundaries(self, target, expected):
        guess = horizon_from_target_date(target, self.TODAY)
        assert guess.horizon == expected
        assert guess.horizon_reason and expected in guess.horizon_reason


class TestRenderHorizonMatrix:
    def test_surfaces_preferences_and_classified_goals_only(self):
        inputs = GoalHorizonInputs(
            preferences=["prefers mornings"],
            other_goals=[
                {"title": "Ship v1", "horizon": "short_term"},
                {"title": "Grow the team", "horizon": "long_term"},
                {"title": "Unclassified aim", "horizon": None},  # no horizon → not shown
            ],
        )
        matrix = render_horizon_matrix(inputs)
        assert "prefers mornings" in matrix
        assert "Ship v1 (short term)" in matrix
        assert "Grow the team (long term)" in matrix
        assert "Unclassified aim" not in matrix

    def test_empty_when_nothing_to_add(self):
        assert render_horizon_matrix(GoalHorizonInputs(preferences=[], other_goals=[])) == ""


class TestGatherGoalHorizonInputs:
    @pytest.mark.asyncio
    async def test_excludes_the_goal_itself_and_caps_preferences(self):
        goal_id = uuid7()
        db = AsyncMock()
        with (
            patch(f"{INPUTS_MODULE}.load_preferences", new=AsyncMock(return_value=[f"p{i}" for i in range(20)])),
            patch(
                f"{INPUTS_MODULE}.load_open_goals",
                new=AsyncMock(
                    return_value=[
                        {"id": goal_id, "title": "self", "horizon": None},
                        {"id": uuid7(), "title": "other", "horizon": "long_term"},
                    ]
                ),
            ),
        ):
            inputs = await gather_goal_horizon_inputs(db, uuid7(), goal_id)

        assert len(inputs.preferences) == 8  # GOAL_HORIZON_PREFERENCES_LIMIT
        assert [g["title"] for g in inputs.other_goals] == ["other"]  # self excluded
        db.commit.assert_awaited_once()  # read txn closed before the LLM call


class TestCallGoalHorizonGuessLlm:
    @pytest.mark.asyncio
    async def test_uses_medium_tier_and_renders_the_matrix(self):
        fake_service = AsyncMock(spec=LlmService)
        fake_service.complete = AsyncMock(
            return_value=LlmCompletionResult(
                text='{"horizon": "long_term", "horizon_reason": "long_term — an ongoing aim"}',
                model="fake",
                provider="fake",
                usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
            )
        )
        inputs = GoalHorizonInputs(
            preferences=["likes deadlines"], other_goals=[{"title": "Ship v1", "horizon": "short_term"}]
        )
        with patch.object(llm_service_module, "llm_service", fake_service):
            result = await call_goal_horizon_guess_llm(uuid7(), "Learn to cook", "Weeknight meals", inputs)

        assert result == GoalHorizonGuess(horizon="long_term", horizon_reason="long_term — an ongoing aim")
        kwargs = fake_service.complete.call_args.kwargs
        assert kwargs["tier"] == "medium"
        user_message = kwargs["messages"][-1].content
        assert "Title: Learn to cook" in user_message
        assert "Description: Weeknight meals" in user_message
        assert "likes deadlines" in user_message
        assert "Ship v1 (short term)" in user_message


class TestGuessGoalHorizon:
    async def _run(self, goal, guess=None, update_side_effect=None):
        with (
            patch(f"{JOB_MODULE}.local_session") as mock_session_factory,
            patch(f"{JOB_MODULE}.crud_goals") as mock_crud,
            patch(f"{JOB_MODULE}.gather_goal_horizon_inputs", new=AsyncMock(return_value=GoalHorizonInputs([], []))),
            patch(f"{JOB_MODULE}.call_goal_horizon_guess_llm", new=AsyncMock(return_value=guess)) as mock_llm,
            patch(f"{JOB_MODULE}.record_goal_horizon_decision", new=AsyncMock()) as mock_audit,
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            mock_crud.get = AsyncMock(return_value=goal)
            mock_crud.update = AsyncMock(side_effect=update_side_effect)
            await guess_goal_horizon({"job_try": 1}, str(uuid7()))
        return mock_crud, mock_llm, mock_audit

    @pytest.mark.asyncio
    async def test_dateless_goal_fills_horizon_and_reason_with_a_conditional_write(self):
        goal = _goal()
        guess = GoalHorizonGuess(horizon="long_term", horizon_reason="long_term — an ongoing aim")
        mock_crud, mock_llm, mock_audit = await self._run(goal, guess)

        mock_llm.assert_called_once()  # no target_date → the model decides
        kwargs = mock_crud.update.call_args.kwargs
        assert kwargs["object"] == {"horizon": "long_term", "horizon_reason": "long_term — an ongoing aim"}
        assert kwargs["id"] == goal["id"]
        # the "still empty" check is in the WHERE clause, so a value set meanwhile can't be overwritten
        assert kwargs["horizon"] is None and kwargs["is_deleted"] is False
        assert mock_audit.call_args.kwargs["short_circuited"] is False

    @pytest.mark.asyncio
    async def test_dated_goal_short_circuits_without_calling_the_llm(self):
        goal = _goal(target_date=date(2099, 1, 1))  # far future → long_term, no model call
        mock_crud, mock_llm, mock_audit = await self._run(goal)

        mock_llm.assert_not_called()
        assert mock_crud.update.call_args.kwargs["object"]["horizon"] == "long_term"
        assert mock_audit.call_args.kwargs["short_circuited"] is True

    @pytest.mark.asyncio
    async def test_horizon_already_set_means_no_llm_call(self):
        mock_crud, mock_llm, _ = await self._run(_goal(horizon="short_term"))
        mock_llm.assert_not_called()
        mock_crud.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_user_set_it_while_llm_was_thinking(self):
        guess = GoalHorizonGuess(horizon="long_term")
        mock_crud, _, mock_audit = await self._run(_goal(), guess, NoResultFound())
        mock_crud.update.assert_called_once()  # tried, found nothing to update, no error
        mock_audit.assert_not_called()  # nothing written → nothing logged

    @pytest.mark.asyncio
    async def test_unsure_guess_writes_nothing(self):
        mock_crud, _, _ = await self._run(_goal(), GoalHorizonGuess(horizon=None))
        mock_crud.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_deleted_goal_is_a_noop(self):
        mock_crud, mock_llm, _ = await self._run(None)
        mock_llm.assert_not_called()
        mock_crud.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_llm_failure_retries_and_writes_nothing(self):
        with (
            patch(f"{JOB_MODULE}.local_session") as mock_session_factory,
            patch(f"{JOB_MODULE}.crud_goals") as mock_crud,
            patch(f"{JOB_MODULE}.gather_goal_horizon_inputs", new=AsyncMock(return_value=GoalHorizonInputs([], []))),
            patch(f"{JOB_MODULE}.call_goal_horizon_guess_llm", new=AsyncMock(side_effect=RuntimeError("down"))),
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            mock_crud.get = AsyncMock(return_value=_goal())
            mock_crud.update = AsyncMock()
            with pytest.raises(Retry):
                await guess_goal_horizon({"job_try": 1}, str(uuid7()))
        mock_crud.update.assert_not_called()


class TestWorkerRegistration:
    def test_guess_job_registered_with_bounded_retries(self):
        registered = {job.name: job for job in WorkerSettings.functions}  # type: ignore[attr-defined]
        assert registered["guess_goal_horizon"].max_tries == GOAL_HORIZON_GUESS_MAX_TRIES == 3
