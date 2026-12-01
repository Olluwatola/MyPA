"""Dev eval runner (Feature 1.10.10.a / engine-1 fix 6).

Feeds a few realistic sample inputs through the REAL extraction engine (and, cheaply, the
onboarding goal-synthesis pass) against local Ollama, and prints the extracted tasks/goals so Tola
can eyeball the rebuilt engines against a real model. NOT a scored golden-set harness.

Env-gated like tests/test_ollama_tool_smoke.py: exits cleanly if Ollama isn't reachable. No DB is
needed — the ledger write (Feature 1.14) is stubbed out, since this only eyeballs model output.

Run:   uv run python -m src.scripts.eval_samples
Model: OLLAMA_SMOKE_MODEL env var (default qwen2.5:7b — must be tool/JSON-capable).
"""

import asyncio
import os
from uuid import uuid4

import httpx

from ..app.core.config import settings
from ..app.core.llm import service as llm_service_module
from ..app.core.llm.extraction import call_extraction_llm
from ..app.core.llm.onboarding_synthesis import call_goal_synthesis_llm
from ..app.core.llm.providers.openai_compatible_provider import OpenAiCompatibleLlmProvider
from ..app.core.llm.service import LlmService

MODEL = os.getenv("OLLAMA_SMOKE_MODEL", "qwen2.5:7b")

# (source_type, content) — content is what the real engine receives after channel parsing.
SAMPLES: list[tuple[str, str]] = [
    (
        "email",
        "From: Jamie <jamie@acme.com>\nSubject: Q3 report + lunch\n\nHi — can you send me the Q3 "
        "revenue report by this Friday? Also let's grab lunch next week to talk through the hiring plan.",
    ),
    (
        "conversation",
        "I really want to get back into running — aiming for a half marathon in the spring. Oh, and "
        "remind me to renew my passport, it expires in March.",
    ),
    (
        "calendar",
        "Event: Dentist appointment\nWhen: next Tuesday 9:00am\nNotes: bring the insurance card and ask "
        "about the night guard.",
    ),
]

# (source, one-line summary) pairs — the shape onboarding synthesis gets after per-item extraction.
SYNTH_SUMMARIES: list[tuple[str, str]] = [
    ("email", "Several threads planning a company offsite in Lisbon in Q4."),
    ("email", "Recurring messages coordinating the launch of the new mobile app."),
    ("calendar", "Three meetings this week with the design team on the mobile app redesign."),
    ("calendar", "A standing weekly 1:1 with a new direct report, Priya."),
]


def _ollama_reachable() -> bool:
    root = settings.OLLAMA_BASE_URL.removesuffix("/v1")
    try:
        return httpx.get(root, timeout=2.0).status_code < 500
    except httpx.HTTPError:
        return False


def _use_ollama_for_every_tier() -> None:
    """Route all three tiers to local Ollama and stub the ledger write — a dev eval needs neither a
    paid provider nor a running DB."""
    provider = OpenAiCompatibleLlmProvider(
        base_url=settings.OLLAMA_BASE_URL,
        api_key=settings.OLLAMA_API_KEY.get_secret_value(),
        model=MODEL,
        provider_label="ollama",
    )
    llm_service_module.llm_service = LlmService({"low": provider, "medium": provider, "high": provider})

    async def _skip_ledger(**_: object) -> None:  # the ledger needs a DB; irrelevant to eyeballing output
        return None

    llm_service_module.record_usage = _skip_ledger  # type: ignore[assignment]


async def main() -> None:
    if not _ollama_reachable():
        print(f"Ollama not reachable at {settings.OLLAMA_BASE_URL} — skipping eval run.")
        return

    _use_ollama_for_every_tier()
    user_id = uuid4()

    print(f"=== Extraction samples (model={MODEL}) ===\n")
    for source, content in SAMPLES:
        result = await call_extraction_llm(user_id, content, [])
        print(f"--- {source}: {content.splitlines()[0]}")
        print(f"    summary: {result.summary}")
        for task in result.tasks:
            print(f"    TASK ({task.confidence:.2f}) {task.title} - due={task.due_date} urgency={task.urgency}")
        for goal in result.goals:
            print(f"    GOAL ({goal.confidence:.2f}) {goal.title} [{goal.horizon}]")
        print()

    print("=== Onboarding synthesis (cross-item goals) ===\n")
    synth = await call_goal_synthesis_llm(user_id, SYNTH_SUMMARIES)
    for goal in synth.suggested_goals:
        print(f"    GOAL {goal.title} [{goal.horizon}] - {goal.description}")


if __name__ == "__main__":
    asyncio.run(main())
