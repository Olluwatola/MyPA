"""The onboarding goal-synthesis pass — a separate synthesis over the just-created summaries
from one onboarding ingestion run, not a reuse of the per-item extraction pipeline's `goals`
JSONB. Per-item extraction is processed blind to every other item, so it structurally cannot
produce the cross-item pattern-spotting ("recurring," "themes") the PRD asks for here.

Tier: `medium`, not `high` — a lighter synthesis over already-summarized text, and unlike
extraction nothing it produces is auto-created (every suggestion stays an unchecked checklist
item until a human ticks it).

Cluster-then-synthesize (1.10.9 fix 1 / N-19): instead of flat-concatenating every summary into
one unbounded call, the run's summaries are embedded and greedily clustered by cosine, and one
`medium` call runs per cluster with >=2 related items (singletons are dropped — a lone item
rarely implies a trackable goal). This bounds each call's input and asks the model to find a
theme inside a related group rather than across a random pile.
"""

import uuid as uuid_pkg
from typing import Any

from ...schemas.goal import GoalSynthesisResult, SuggestedGoal
from ..config import settings
from ..goals.context import format_goals_for_prompt
from . import service
from .context import clamp_item
from .embedding_model import embed_texts
from .provider import LlmMessage, LlmProviderResponseFormat
from .similarity import cosine_similarity
from .validation_retry import run_with_validation_retry

# Bump when SYSTEM_PROMPT or the cluster-then-synthesize procedure changes meaningfully, so every
# onboarding `ai_decision_log` row traces to the exact behaviour that produced it (1.10.9 fix 3 /
# D-11). Mirrors EXTRACTION_PROMPT_VERSION in core/llm/extraction.py.
ONBOARDING_SYNTHESIS_PROMPT_VERSION = "onboarding_synthesis@1"

# Open goals injected into each synthesis prompt so the model avoids re-proposing what the user
# already has (1.10.9 fix 2 / N-56). The downstream classify pass is the authoritative backstop.
MAX_INJECTED_GOALS = 20

SYSTEM_PROMPT = (
    "You are reviewing a small group of related short summaries distilled from a user's recent "
    "starred/important emails and upcoming calendar events, gathered during onboarding. They were "
    "grouped because they look related. Find the cross-item theme — a recurring thread, a shared "
    "commitment, an upcoming effort more than one item points to — and propose 1 to 3 candidate goals "
    "a personal assistant app could help the user track. Each candidate needs a short title, an optional "
    "one-sentence description, and a horizon (short_term or long_term) if reasonably clear; leave horizon "
    "out if it isn't. If the user's existing goals are listed, do not propose a goal they already have. "
    "Do not invent goals unrelated to the provided summaries."
)

SYNTHESIS_RESPONSE_FORMAT = LlmProviderResponseFormat(
    name="synthesize_onboarding_goals", schema_=GoalSynthesisResult.model_json_schema()
)


async def call_goal_synthesis_llm(
    user_id: uuid_pkg.UUID, summaries: list[tuple[str, str]], open_goals: list[dict[str, Any]]
) -> GoalSynthesisResult:
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    content = "\n".join(f"[{source}] {summary}" for source, summary in summaries)
    if open_goals:
        content = f"{content}\n\nThe user's existing goals:\n{format_goals_for_prompt(open_goals)}"
    return await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="medium",
        messages=[LlmMessage(role="system", content=SYSTEM_PROMPT), LlmMessage(role="user", content=content)],
        response_format=SYNTHESIS_RESPONSE_FORMAT,
        validate=GoalSynthesisResult.model_validate_json,
        user_id=user_id,
        call_type="onboarding_synthesis",
    )


def _cluster(embeddings: list[list[float]], threshold: float) -> list[list[int]]:
    """Greedy single-pass clustering by cosine against each cluster's first member (its
    representative). Returns the member indices per cluster, input order preserved."""
    clusters: list[list[int]] = []
    reps: list[list[float]] = []
    for index, embedding in enumerate(embeddings):
        members = next(
            (c for c, rep in zip(clusters, reps, strict=True) if cosine_similarity(embedding, rep) >= threshold),
            None,
        )
        if members is None:
            clusters.append([index])
            reps.append(embedding)
        else:
            members.append(index)
    return clusters


async def synthesize_onboarding_goals(
    user_id: uuid_pkg.UUID, summaries: list[tuple[str, str]], open_goals: list[dict[str, Any]]
) -> tuple[list[SuggestedGoal], int, int]:
    """Cluster the run's summaries and synthesize goals per cluster with >=2 related items —
    singletons are dropped and each call's input is bounded (closes N-19's flat-concat overflow).
    An individual over-large summary is clamped first (secondary safety net, reused from chat).
    Returns the combined suggestions, the number of synthesis calls made (one per qualifying
    cluster), and the total cluster count — the last two feed the decision log."""
    clamped = [(source, await clamp_item(summary, user_id)) for source, summary in summaries]
    embeddings = await embed_texts([summary for _, summary in clamped])
    clusters = _cluster(embeddings, settings.ONBOARDING_CLUSTER_SIMILARITY_THRESHOLD)

    injected = open_goals[:MAX_INJECTED_GOALS]
    suggestions: list[SuggestedGoal] = []
    calls = 0
    for members in clusters:
        if len(members) < 2:
            continue
        calls += 1
        result = await call_goal_synthesis_llm(user_id, [clamped[i] for i in members], injected)
        suggestions.extend(result.suggested_goals)
    return suggestions, calls, len(clusters)
