"""ARQ worker entry point: `uv run arq src.app.core.worker.WorkerSettings`.

The worker is a separate process from the FastAPI app — `on_startup` re-initializes the
LLM tiers + embedding model exactly like `core/setup.py`'s lifespan does at API startup,
since neither carries over from the API process.
"""

from typing import Any

import structlog
from arq import func
from arq.connections import RedisSettings
from arq.cron import cron

from .briefing.jobs import (
    BRIEFING_FOLLOW_UP_MAX_TRIES,
    BRIEFING_JOB_TIMEOUT_SECONDS,
    BRIEFING_MAX_TRIES,
    enqueue_due_briefings,
    run_morning_briefing,
    send_briefing_follow_up,
)
from .chat.jobs import run_chat_reply
from .config import settings
from .goals.jobs import GOAL_HORIZON_GUESS_MAX_TRIES, guess_goal_horizon
from .integrations.jobs import (
    ONBOARDING_JOB_TIMEOUT_SECONDS,
    ONBOARDING_MAX_TRIES,
    process_calendar_webhook,
    process_gmail_notification,
    pull_gmail_pubsub_notifications,
    renew_watches_before_expiry,
    run_onboarding_ingestion,
)
from .items.passed import close_passed_tasks
from .llm.embedding_model import init_embedding_model
from .memory.extraction_jobs import run_conversation_extraction, sweep_stale_conversation_extractions
from .notion.clarification import post_queued_clarifications
from .notion.completion_sync import sync_status_to_notion
from .notion.jobs import process_notion_content_updated, reconcile_notion_pages, run_notion_initial_extraction
from .password_reset import send_password_reset_email
from .scouring.jobs import apply_scouring_choice, enqueue_due_scouring, run_scouring_scan
from .setup import build_llm_service, close_redis_cache_pool, create_redis_cache_pool
from .tasks.jobs import TASK_FIELD_GUESS_MAX_TRIES, guess_task_fields
from .telegram.jobs import (
    PROCESSING_MAX_TRIES,
    process_telegram_callback,
    process_telegram_message,
    resume_agent_ask,
    resume_agent_run,
    send_telegram_message,
)
from .telegram.navigation import process_telegram_command
from .utils import queue


async def on_startup(ctx: dict[str, Any]) -> None:
    build_llm_service()
    await init_embedding_model()
    # Let worker-side code enqueue follow-on jobs the way the API does (e.g. an agent write tool
    # pushing a task/goal status change to Notion). ARQ sets ctx["redis"] before on_startup runs.
    queue.pool = ctx["redis"]
    # Sets cache.client so jobs can publish to a user's SSE stream (run_chat_reply's assistant turn).
    # The API does this in its lifespan; the worker is a separate process and needs its own.
    await create_redis_cache_pool()


async def on_shutdown(ctx: dict[str, Any]) -> None:
    await close_redis_cache_pool()


async def on_job_start(ctx: dict[str, Any]) -> None:
    """The worker's counterpart to the API's LoggerMiddleware: bind a correlation ID so every
    log line a job emits shares one `job_id` (and attempt). Jobs log via stdlib logging, which
    picks up these contextvars through the formatter's `merge_contextvars` foreign pre-chain.
    The function name already appears as the structlog `logger` field (`add_logger_name`)."""
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(job_id=ctx.get("job_id"), job_try=ctx.get("job_try"))


async def on_job_end(ctx: dict[str, Any]) -> None:
    structlog.contextvars.clear_contextvars()


class WorkerSettings:
    # max_tries wraps every non-cron job for real ARQ-level retry (a plain uncaught
    # exception in a job function is NOT retried by ARQ's own default — only a job that
    # raises arq.Retry is; see jobs.py's own docstrings). Cron jobs (below) don't need
    # this — arq.cron() reschedules purely from wall-clock, so a failed tick is already
    # "retried" for free by the next one. process_calendar_webhook and
    # run_onboarding_ingestion also get a raised `timeout` — both re-list a full
    # multi-item window (not just a delta), so their worst-case single-attempt runtime can
    # exceed ARQ's 300s default, especially on a user's first-ever pass with no
    # `ingestion_sync` rows yet to skip.
    functions = [
        func(process_gmail_notification, max_tries=5),
        func(process_calendar_webhook, max_tries=5, timeout=600),
        func(run_onboarding_ingestion, max_tries=ONBOARDING_MAX_TRIES, timeout=ONBOARDING_JOB_TIMEOUT_SECONDS),
        func(send_telegram_message, max_tries=5),
        # One try: the person can ask again, and a retry could send two links.
        func(send_password_reset_email, max_tries=1, keep_result=0),
        # The high max_tries exists only to let the per-chat processing-lock contention retry
        # (see jobs.py's docstring) actually happen — a genuinely failed turn still just
        # propagates uncaught after the lock is held, which ARQ never retries regardless
        # of max_tries, so this does not reopen the door to duplicate side effects.
        func(process_telegram_message, max_tries=PROCESSING_MAX_TRIES, timeout=600),
        func(process_telegram_callback, max_tries=5),
        # A failed resume propagates uncaught (ARQ won't retry it) rather than risk re-running a
        # just-executed write — same single-attempt contract as process_telegram_message.
        func(resume_agent_run, max_tries=1, timeout=600),
        # Same single-attempt contract as resume_agent_run — a failed ask resume propagates uncaught.
        func(resume_agent_ask, max_tries=1, timeout=600),
        func(process_telegram_command, max_tries=3),
        # Single-attempt, like process_telegram_message after its lock: a failed in-app reply
        # propagates uncaught rather than risk a duplicate assistant row / duplicate SSE push.
        # timeout=600 (not ARQ's 300s default): the agent makes several sequential model calls
        # (classify + the ReAct turns), each capped at LLM_CHAT_TIMEOUT_SECONDS per attempt, so a
        # slow run — e.g. the ~140s Gemini turns of N-68 stacked — blows past 300s and ARQ kills
        # the job with TimeoutError before it can write/publish the reply. 600s fits the agent route.
        func(run_chat_reply, max_tries=1, timeout=600),
        # Chunked, potentially many parallel LLM calls per page — a generous timeout
        # relative to the other Notion jobs (see core/notion/initial_extraction.py).
        func(run_notion_initial_extraction, max_tries=3, timeout=1800),
        func(process_notion_content_updated, max_tries=5),
        func(sync_status_to_notion, max_tries=5),
        # A failed extraction propagates uncaught (ARQ won't retry max_tries=1) rather than risk
        # re-running and double-creating tasks/goals — the pipeline's dedup makes a genuine re-run
        # (crash before the watermark advanced) safe, a blind ARQ retry of a half-committed run less so.
        # keep_result=0 so a finished run leaves no result key to block the next turn's re-arm of the
        # same deterministic `_job_id` (Feature 1.10.8 — the debounce depends on being able to
        # re-enqueue right after a run completes).
        func(run_conversation_extraction, max_tries=1, keep_result=0),
        func(guess_task_fields, max_tries=TASK_FIELD_GUESS_MAX_TRIES),
        func(guess_goal_horizon, max_tries=GOAL_HORIZON_GUESS_MAX_TRIES),
        # Raised timeout: the just-in-time Notion re-check before a briefing has no limit of
        # its own (decided 2026-10-07), so the whole job gets the same 30 min as onboarding.
        func(run_morning_briefing, max_tries=BRIEFING_MAX_TRIES, timeout=BRIEFING_JOB_TIMEOUT_SECONDS),
        func(send_briefing_follow_up, max_tries=BRIEFING_FOLLOW_UP_MAX_TRIES),
        # A failed scan propagates uncaught (ARQ won't retry) — the next 5-min tick re-scans, and the
        # calendar read is already HTTP-retried inside calendar_list_events.
        func(run_scouring_scan, max_tries=1),
        # Idempotent (guards on scheduled_event_id) and the calendar create is HTTP-retried inside;
        # max_tries=1 so a job retry can never double-book the user's calendar (Feature 1.12 risk).
        func(apply_scouring_choice, max_tries=1),
    ]
    cron_jobs = [
        cron(pull_gmail_pubsub_notifications, second={0, 15, 30, 45}),  # every 15s
        cron(renew_watches_before_expiry, minute=0),  # hourly
        # Daily safety net for users with the briefing OFF — briefing users get the PRD's
        # just-in-time re-check before each briefing instead (core/notion/jobs.py).
        cron(reconcile_notion_pages, hour=5, minute=0),  # daily, arbitrary time
        cron(post_queued_clarifications, minute=20),  # hourly
        cron(close_passed_tasks, minute=40),  # hourly
        cron(enqueue_due_briefings, minute=set(range(0, 60, 5))),  # every 5 min
        cron(enqueue_due_scouring, minute=set(range(0, 60, 5))),  # every 5 min (Feature 1.12)
        # Crash backstop for the debounced memory extraction (Feature 1.10.8): catches conversations
        # whose in-flight idle timer was lost to a worker restart. Coarser than the 5-min idle window.
        cron(sweep_stale_conversation_extractions, minute={0, 15, 30, 45}),  # every 15 min
    ]
    on_startup = on_startup
    on_shutdown = on_shutdown
    on_job_start = on_job_start
    on_job_end = on_job_end
    redis_settings = RedisSettings(host=settings.REDIS_QUEUE_HOST, port=settings.REDIS_QUEUE_PORT)
