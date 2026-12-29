"""Background AI guess for a manually-created task's empty `urgency`/`effort_level`
(decisions-log.md 2026-09-24). `POST /tasks` saves right away with defaults
(`urgency="medium"`, `effort_level=None`) and enqueues this job for the field(s) the user
left empty. If the AI call keeps failing, the defaults simply stay.

Since 1.10.12 the guess is contextual (engine-9): it first gathers the user's preferences, past
manual ratings, goals + goal health and the surrounding deadline/calendar pile, and writes a short
grounded reason alongside each rated field.
"""

import uuid as uuid_pkg
from datetime import UTC, datetime
from typing import Any

from arq import Retry
from sqlalchemy.exc import NoResultFound

from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...crud.crud_tasks import crud_tasks
from ...crud.crud_users import crud_users
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ..briefing.schedule import today_line
from ..db.database import local_session
from ..integrations.jobs import _retry_delay_seconds
from ..items.sticky import TASK_STICKY_FLAGS
from ..llm.task_field_guess import TASK_FIELD_GUESS_PROMPT_VERSION, call_task_field_guess_llm
from ..logger import logging
from .priority_inputs import gather_task_priority_inputs

logger = logging.getLogger(__name__)

TASK_FIELD_GUESS_MAX_TRIES = 3


async def guess_task_fields(ctx: dict[str, Any], task_id: str, fields: list[str]) -> None:
    """Only ever fills requested fields whose sticky flag is still unset. A plain uncaught
    exception is never retried by ARQ, so an LLM failure raises `arq.Retry` with backoff,
    bounded by `TASK_FIELD_GUESS_MAX_TRIES` (core/worker.py)."""
    async with local_session() as db:
        task = await crud_tasks.get(db=db, id=uuid_pkg.UUID(task_id), is_deleted=False)
        if not task:
            return  # deleted meanwhile

        still_needed = [field for field in fields if not task[TASK_STICKY_FLAGS[field]]]
        if not still_needed:
            return  # the user already set every requested field by hand

        user = await crud_users.get(db=db, id=task["user_id"])
        if not user:
            return  # user gone meanwhile

        try:
            inputs = await gather_task_priority_inputs(db, user, task)  # commits the read txn before the call
            guess = await call_task_field_guess_llm(
                task, still_needed, inputs, today_line(user, datetime.now(UTC))
            )
        except Exception as exc:
            logger.exception(f"Task field guess failed for task {task_id}; retrying.")
            raise Retry(defer=_retry_delay_seconds(ctx.get("job_try", 1))) from exc

        rated: list[str] = []
        for field in still_needed:
            value = getattr(guess, field)
            if value is None:
                continue
            changes: dict[str, Any] = {field: value}
            reason = getattr(guess, f"{field}_reason")
            if reason is not None:
                changes[f"{field}_reason"] = reason
            # The sticky flag is part of the WHERE clause, so a user edit that landed while
            # the LLM was thinking can't be overwritten — no read-then-write gap. The reason rides
            # the same conditional update, so it can't land on a field the user meanwhile set by hand.
            flag_still_unset: dict[str, Any] = {TASK_STICKY_FLAGS[field]: False}
            try:
                await crud_tasks.update(db=db, object=changes, id=task["id"], is_deleted=False, **flag_still_unset)
                rated.append(field)
            except NoResultFound:
                continue

        # One decision-log row per completed guess — metadata only, no task content (CLAUDE.md
        # four-services: redaction/PHI-access N/A for a single-user own-data field guess; budget is
        # recorded by 1.14's gateway on the call itself).
        await crud_ai_decision_logs.create(
            db=db,
            object=AiDecisionLogCreateInternal(
                user_id=task["user_id"],
                conversation_id=None,  # this engine has no conversation (nullable seam, 1.10.10)
                prompt_version=TASK_FIELD_GUESS_PROMPT_VERSION,
                steps=1,  # one-shot, no reflection (Tola)
                verified=False,
                tools=[{"engine": "task_field_guess", "fields_rated": rated, "tier": "medium"}],
            ),
        )
