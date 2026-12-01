"""Onboarding goal suggestions must never silently re-offer a goal the user already has, and
when a candidate matches an existing OPEN goal they get the option to *extend* it rather than
create a duplicate (decisions-log.md 2026-09-24, 1.10.9 / N-56). Handled in two places:

1. `classify_goal_suggestions` — in the onboarding job, right after synthesis. A near-dup of an
   OPEN goal is tagged as an extend (`extends_goal_id` set) so the checklist shows "extend goal
   X"; a near-dup of any other pooled goal (paused/closed/deleted) is dropped (the user has it);
   the rest are kept as new-goal suggestions. This matters because the same onboarding run
   auto-creates confident email goals through the extraction pipeline first.
2. `resolve_checked_suggestions` — in `POST /onboarding/goals`. Minutes can pass between synthesis
   and submit (a chat message could create the same goal meanwhile), and the client posts the
   suggestions back, so neither the match nor the posted `extends_goal_id` can be trusted as-is.

Same goal pool and threshold as chat/email dedup (`goal_dedup_spec()`). Built on the lower-level
dedup functions rather than `resolve_candidates`, since a suggestion has no confidence score to
order by. Enriching an extend reuses `fill_blanks` — blanks only, sticky fields respected.
"""

import uuid as uuid_pkg
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...models.goal import Goal
from ...schemas.goal import SuggestedGoal
from ..items.dedup import fill_blanks, find_best_match, goal_dedup_spec, is_open_match, load_dedup_pool
from ..llm.embedding_model import embed_texts


async def _match_suggestions(
    db: AsyncSession, user_id: uuid_pkg.UUID, suggestions: list[SuggestedGoal]
) -> list[tuple[SuggestedGoal, dict[str, Any] | None]]:
    """Each suggestion paired with the existing goal it duplicates, or `None`."""
    if not suggestions:
        return []
    spec = goal_dedup_spec()
    pool = await load_dedup_pool(db, spec, user_id)
    if not pool:
        return [(suggestion, None) for suggestion in suggestions]

    embeddings = await embed_texts([s.title for s in suggestions] + [goal["title"] for goal in pool])
    suggestion_embeddings, pool_embeddings = embeddings[: len(suggestions)], embeddings[len(suggestions) :]
    paired: list[tuple[SuggestedGoal, dict[str, Any] | None]] = []
    for suggestion, embedding in zip(suggestions, suggestion_embeddings, strict=True):
        match = find_best_match(embedding, pool, pool_embeddings, spec.similarity_threshold)
        paired.append((suggestion, match[0] if match else None))
    return paired


async def _load_open_goal(db: AsyncSession, user_id: uuid_pkg.UUID, goal_id: uuid_pkg.UUID) -> dict[str, Any] | None:
    """The user's own open, non-deleted goal by id, with the columns `fill_blanks` needs — or
    `None` if it isn't one (deleted, closed, or another user's). The trust boundary for a
    client-posted `extends_goal_id` (1.10.9 §7)."""
    stmt = select(
        Goal.id,
        Goal.description,
        Goal.horizon,
        Goal.target_date,
        Goal.description_manually_set,
    ).where(Goal.id == goal_id, Goal.user_id == user_id, Goal.status == "open", Goal.is_deleted.is_(False))
    row = (await db.execute(stmt)).mappings().first()
    return dict(row) if row else None


async def classify_goal_suggestions(
    db: AsyncSession, user_id: uuid_pkg.UUID, suggestions: list[SuggestedGoal]
) -> list[SuggestedGoal]:
    """A near-dup of an OPEN goal is tagged as an extend (`extends_goal_id` set); a near-dup of
    any other pooled goal is dropped; anything unmatched is kept as a new-goal suggestion. No
    writes — the user still ticks each candidate on the checklist."""
    kept: list[SuggestedGoal] = []
    for suggestion, match in await _match_suggestions(db, user_id, suggestions):
        if match is None:
            kept.append(suggestion)
        elif is_open_match(match):
            kept.append(suggestion.model_copy(update={"extends_goal_id": match["id"]}))
    return kept


async def resolve_checked_suggestions(
    db: AsyncSession, user_id: uuid_pkg.UUID, suggestions: list[SuggestedGoal]
) -> list[SuggestedGoal]:
    """Only the checked suggestions that should become NEW goals. A checked extend whose posted
    `extends_goal_id` is (re-validated as) the user's own open goal enriches that goal's blanks and
    is not created; a posted id that no longer resolves falls back to the embedding match. For
    everything else: an open match gets its blanks filled, any other match is skipped, no match is
    created. All `commit=False` — joins the caller's transaction."""
    spec = goal_dedup_spec()
    direct: list[SuggestedGoal] = []
    for suggestion in suggestions:
        if suggestion.extends_goal_id is not None:
            goal = await _load_open_goal(db, user_id, suggestion.extends_goal_id)
            if goal is not None:
                await fill_blanks(db, spec, goal, suggestion.model_dump())
                continue
            # The posted id isn't one of the user's own open goals — never trusted; match instead.
        direct.append(suggestion)

    to_create: list[SuggestedGoal] = []
    for suggestion, match in await _match_suggestions(db, user_id, direct):
        if match is None:
            to_create.append(suggestion)
        elif is_open_match(match):
            await fill_blanks(db, spec, match, suggestion.model_dump())
    return to_create
