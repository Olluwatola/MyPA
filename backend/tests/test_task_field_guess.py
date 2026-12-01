"""Unit tests for the contextual manual-create AI guess (1.10.12): the `medium`-tier LLM call
(core/llm/task_field_guess.py), its priority-context gatherer (core/tasks/priority_inputs.py), and
the ARQ job (core/tasks/jobs.py) — it gathers context, fills only requested fields that are still
empty and non-sticky (with a grounded reason each), writes one decision-log row, and leaves the
defaults on failure."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from arq import Retry
from sqlalchemy.exc import NoResultFound
from uuid6 import uuid7

from src.app.core.llm import service as llm_service_module
from src.app.core.llm.provider import LlmCompletionResult, LlmUsage
from src.app.core.llm.service import LlmService
from src.app.core.llm.task_field_guess import call_task_field_guess_llm
from src.app.core.tasks import priority_inputs
from src.app.core.tasks.jobs import TASK_FIELD_GUESS_MAX_TRIES, guess_task_fields
from src.app.core.tasks.priority_inputs import TaskPriorityInputs
from src.app.core.worker import WorkerSettings
from src.app.schemas.task import TaskFieldGuess

JOB_MODULE = "src.app.core.tasks.jobs"
INPUTS_MODULE = "src.app.core.tasks.priority_inputs"


def _task(**overrides) -> dict:
    return {
        "id": uuid7(),
        "user_id": uuid7(),
        "title": "Prepare board deck",
        "description": None,
        "due_date": None,
        "urgency_manually_set": False,
        "effort_level_manually_set": False,
    } | overrides


def _inputs(**overrides) -> TaskPriorityInputs:
    base = {
        "preferences": [],
        "past_ratings": [],
        "goal_activity": [],
        "open_tasks": [],
        "open_tasks_not_shown": 0,
        "calendar_status": None,
        "calendar": [],
    }
    return TaskPriorityInputs(**(base | overrides))


def _result(rows: list[dict]) -> MagicMock:
    result = MagicMock()
    result.mappings.return_value.all.return_value = rows
    return result


class TestCallTaskFieldGuessLlm:
    @pytest.mark.asyncio
    async def test_medium_tier_requested_fields_and_context_rendered(self):
        fake_service = AsyncMock(spec=LlmService)
        fake_service.complete = AsyncMock(
            return_value=LlmCompletionResult(
                text='{"effort_level": "deep_focus", "effort_level_reason": "needs sustained writing"}',
                model="fake",
                provider="fake",
                usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
            )
        )
        inputs = _inputs(
            preferences=["I protect my mornings"],
            open_tasks=[{"title": "File Q3 invoice", "due_date": None, "urgency": "high", "goal_title": None}],
        )
        with patch.object(llm_service_module, "llm_service", fake_service):
            result = await call_task_field_guess_llm(_task(), ["effort_level"], inputs)

        assert result == TaskFieldGuess(effort_level="deep_focus", effort_level_reason="needs sustained writing")
        kwargs = fake_service.complete.call_args.kwargs
        assert kwargs["tier"] == "medium"
        system_message = kwargs["messages"][0].content
        user_message = kwargs["messages"][-1].content
        assert "reason" in system_message.lower()  # asks for the grounded reason
        assert "Fields to fill: effort_level" in user_message
        assert "I protect my mornings" in user_message  # preferences rendered
        assert "File Q3 invoice" in user_message  # the competing pile rendered


class TestGuessTaskFields:
    async def _run(self, task, guess=None, update_side_effect=None, fields=None):
        with (
            patch(f"{JOB_MODULE}.local_session") as mock_session_factory,
            patch(f"{JOB_MODULE}.crud_tasks") as mock_crud,
            patch(f"{JOB_MODULE}.crud_users") as mock_users,
            patch(f"{JOB_MODULE}.crud_ai_decision_logs") as mock_decision,
            patch(f"{JOB_MODULE}.gather_task_priority_inputs", new=AsyncMock(return_value=_inputs())),
            patch(f"{JOB_MODULE}.call_task_field_guess_llm", new=AsyncMock(return_value=guess)) as mock_llm,
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            mock_crud.get = AsyncMock(return_value=task)
            mock_crud.update = AsyncMock(side_effect=update_side_effect)
            mock_users.get = AsyncMock(return_value={"id": (task or {}).get("user_id"), "timezone": "UTC"})
            mock_decision.create = AsyncMock()
            await guess_task_fields({"job_try": 1}, str(uuid7()), fields or ["urgency", "effort_level"])
        return mock_crud, mock_llm, mock_decision

    @pytest.mark.asyncio
    async def test_fills_requested_fields_with_flag_checked_at_write_time(self):
        task = _task()
        mock_crud, _, _ = await self._run(task, guess=TaskFieldGuess(urgency="high", effort_level="passive"))

        assert mock_crud.get.call_args.kwargs["is_deleted"] is False
        calls = [call.kwargs for call in mock_crud.update.call_args_list]
        assert calls[0]["object"] == {"urgency": "high"}
        assert calls[0]["urgency_manually_set"] is False and calls[0]["is_deleted"] is False
        assert calls[1]["object"] == {"effort_level": "passive"}
        assert calls[1]["effort_level_manually_set"] is False and calls[1]["is_deleted"] is False

    @pytest.mark.asyncio
    async def test_reason_is_written_alongside_its_field(self):
        mock_crud, _, _ = await self._run(
            _task(), guess=TaskFieldGuess(urgency="high", urgency_reason="competes with the invoice due the same day")
        )
        assert mock_crud.update.call_args_list[0].kwargs["object"] == {
            "urgency": "high",
            "urgency_reason": "competes with the invoice due the same day",
        }

    @pytest.mark.asyncio
    async def test_decision_log_records_the_fields_actually_rated(self):
        _, _, mock_decision = await self._run(_task(), guess=TaskFieldGuess(urgency="high"))
        logged = mock_decision.create.call_args.kwargs["object"]
        assert logged.prompt_version == "task_field_guess@1"
        assert logged.tools[0]["fields_rated"] == ["urgency"]

    @pytest.mark.asyncio
    async def test_field_flagged_since_create_is_not_requested(self):
        _, mock_llm, _ = await self._run(
            _task(urgency_manually_set=True), guess=TaskFieldGuess(effort_level="passive")
        )
        assert mock_llm.call_args.args[1] == ["effort_level"]  # (task, fields, inputs)

    @pytest.mark.asyncio
    async def test_all_fields_flagged_means_no_llm_call(self):
        mock_crud, mock_llm, mock_decision = await self._run(
            _task(urgency_manually_set=True, effort_level_manually_set=True)
        )
        mock_llm.assert_not_called()
        mock_crud.update.assert_not_called()
        mock_decision.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_user_edit_during_llm_call_is_not_overwritten(self):
        mock_crud, _, _ = await self._run(
            _task(),
            guess=TaskFieldGuess(urgency="high", effort_level="passive"),
            update_side_effect=[NoResultFound(), None],  # urgency got flagged mid-call
        )
        assert mock_crud.update.call_count == 2  # the effort_level write still happens

    @pytest.mark.asyncio
    async def test_unrequested_field_from_llm_is_ignored(self):
        mock_crud, _, _ = await self._run(
            _task(), guess=TaskFieldGuess(urgency="high", effort_level="passive"), fields=["effort_level"]
        )
        assert [call.kwargs["object"] for call in mock_crud.update.call_args_list] == [{"effort_level": "passive"}]

    @pytest.mark.asyncio
    async def test_llm_failure_retries_and_keeps_defaults(self):
        with (
            patch(f"{JOB_MODULE}.local_session") as mock_session_factory,
            patch(f"{JOB_MODULE}.crud_tasks") as mock_crud,
            patch(f"{JOB_MODULE}.crud_users") as mock_users,
            patch(f"{JOB_MODULE}.crud_ai_decision_logs") as mock_decision,
            patch(f"{JOB_MODULE}.gather_task_priority_inputs", new=AsyncMock(return_value=_inputs())),
            patch(f"{JOB_MODULE}.call_task_field_guess_llm", new=AsyncMock(side_effect=RuntimeError("down"))),
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            mock_crud.get = AsyncMock(return_value=_task())
            mock_crud.update = AsyncMock()
            mock_users.get = AsyncMock(return_value={"id": uuid7(), "timezone": "UTC"})
            mock_decision.create = AsyncMock()
            with pytest.raises(Retry):
                await guess_task_fields({"job_try": 1}, str(uuid7()), ["urgency"])
        mock_crud.update.assert_not_called()
        mock_decision.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_deleted_task_is_noop(self):
        mock_crud, mock_llm, mock_decision = await self._run(None)
        mock_llm.assert_not_called()
        mock_crud.update.assert_not_called()
        mock_decision.create.assert_not_called()


class TestGatherTaskPriorityInputs:
    def _db(self, rating_rows: list[dict] | None = None) -> MagicMock:
        db = MagicMock()
        db.execute = AsyncMock(return_value=_result(rating_rows or []))  # feeds _load_past_ratings
        db.commit = AsyncMock()
        return db

    async def _gather(self, db, task, calendar=None):
        with (
            patch(f"{INPUTS_MODULE}.load_preferences", new=AsyncMock(return_value=[])),
            patch(f"{INPUTS_MODULE}.load_open_goals", new=AsyncMock(return_value=[])),
            patch(f"{INPUTS_MODULE}._load_goal_activity", new=AsyncMock(return_value=[])),
            patch(
                f"{INPUTS_MODULE}._load_open_tasks",
                new=AsyncMock(
                    return_value=([{"id": task["id"], "title": "self"}, {"id": uuid7(), "title": "other"}], 0)
                ),
            ),
            patch(f"{INPUTS_MODULE}._load_todays_calendar", new=AsyncMock(return_value=("ok", calendar or []))) as cal,
        ):
            user = {"id": task["user_id"], "timezone": "UTC"}
            result = await priority_inputs.gather_task_priority_inputs(db, user, task)
        return result, cal

    @pytest.mark.asyncio
    async def test_no_due_date_skips_the_calendar_and_excludes_the_task_itself(self):
        task = _task(due_date=None)
        result, cal = await self._gather(self._db(), task)

        cal.assert_not_called()
        assert result.calendar_status is None and result.calendar == []
        assert task["id"] not in [row["id"] for row in result.open_tasks]  # the pile is everything else

    @pytest.mark.asyncio
    async def test_due_date_reads_that_days_calendar(self):
        from datetime import date

        task = _task(due_date=date(2026, 12, 25))
        result, cal = await self._gather(self._db(), task)
        cal.assert_awaited_once()
        assert result.calendar_status == "ok"

    @pytest.mark.asyncio
    async def test_past_ratings_keep_only_the_field_the_user_set(self):
        db = self._db(
            rating_rows=[
                {
                    "title": "Taxes",
                    "urgency": "high",
                    "effort_level": "deep_focus",
                    "urgency_manually_set": True,
                    "effort_level_manually_set": False,  # the user never set effort here
                }
            ]
        )
        rows = await priority_inputs._load_past_ratings(db, uuid7(), uuid7())
        assert rows == [{"title": "Taxes", "urgency": "high", "effort_level": None}]


class TestWorkerRegistration:
    def test_guess_job_registered_with_bounded_retries(self):
        registered = {job.name: job for job in WorkerSettings.functions}  # type: ignore[attr-defined]
        assert registered["guess_task_fields"].max_tries == TASK_FIELD_GUESS_MAX_TRIES == 3
