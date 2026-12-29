"""Unit tests for core/goals/onboarding.py — onboarding never silently re-offers a goal the
user already has: a near-dup of an OPEN goal becomes an *extend* (1.10.9 / N-56), a near-dup of
any other pooled goal is dropped, and a checked extend enriches only blank, non-sticky fields of
a re-validated open goal."""

import math
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.goals import onboarding
from src.app.core.items import dedup
from src.app.schemas.goal import SuggestedGoal

MODULE = "src.app.core.goals.onboarding"
BASE = [1.0, 0.0]


def _vector(similarity_to_base: float) -> list[float]:
    return [similarity_to_base, math.sqrt(1 - similarity_to_base**2)]


def _pool_goal(**overrides) -> dict:
    return {
        "id": uuid7(),
        "title": "Close the seed round",
        "description": None,
        "horizon": None,
        "target_date": None,
        "status": "open",
        "is_deleted": False,
        "description_manually_set": False,
    } | overrides


DEDUP = "src.app.core.items.dedup"


@pytest.fixture(autouse=True)
def _judge_says_same():
    async def same(_user_id, pairs):
        return set(range(len(pairs)))

    with (
        patch(f"{DEDUP}.judge_duplicates", new=same),
        patch(f"{DEDUP}.crud_ai_access_audits.create", new=AsyncMock()),
    ):
        yield


def _patches(pool, embeddings):
    return (
        patch(f"{MODULE}.load_dedup_pool", new=AsyncMock(return_value=pool)),
        patch(f"{DEDUP}.embed_texts", new=AsyncMock(return_value=embeddings)),
    )


class TestClassifyGoalSuggestions:
    @pytest.mark.asyncio
    async def test_near_dup_of_open_goal_becomes_an_extend(self, mock_db):
        goal = _pool_goal()
        dup, fresh = SuggestedGoal(title="Raise the seed round"), SuggestedGoal(title="Hire a designer")
        pool_patch, embed_patch = _patches([goal], [BASE, _vector(0.1), BASE])
        with pool_patch, embed_patch:
            kept = await onboarding.classify_goal_suggestions(mock_db, uuid7(), [dup, fresh])

        assert len(kept) == 2
        extend = next(k for k in kept if k.title == "Raise the seed round")
        new = next(k for k in kept if k.title == "Hire a designer")
        assert extend.extends_goal_id == goal["id"]
        assert new.extends_goal_id is None

    @pytest.mark.asyncio
    async def test_near_dup_of_non_open_goal_is_dropped(self, mock_db):
        pool_patch, embed_patch = _patches([_pool_goal(status="paused")], [BASE, BASE])
        with pool_patch, embed_patch:
            kept = await onboarding.classify_goal_suggestions(mock_db, uuid7(), [SuggestedGoal(title="x")])
        assert kept == []

    @pytest.mark.asyncio
    async def test_no_existing_goals_keeps_everything_as_new_without_embedding(self, mock_db):
        suggestions = [SuggestedGoal(title="Hire a designer")]
        pool_patch, embed_patch = _patches([], [])
        with pool_patch, embed_patch as mock_embed:
            kept = await onboarding.classify_goal_suggestions(mock_db, uuid7(), suggestions)
        assert kept == suggestions
        mock_embed.assert_not_called()


class TestResolveCheckedSuggestions:
    @pytest.mark.asyncio
    async def test_checked_extend_enriches_the_named_open_goal_and_is_not_created(self, mock_db):
        goal = _pool_goal()
        suggestion = SuggestedGoal(title="Raise the seed round", description="$1.5M", extends_goal_id=goal["id"])
        with (
            patch(f"{MODULE}._load_open_goal", new=AsyncMock(return_value=goal)) as mock_load,
            patch(f"{MODULE}.fill_blanks", new=AsyncMock()) as mock_fill,
        ):
            to_create = await onboarding.resolve_checked_suggestions(mock_db, uuid7(), [suggestion])

        assert to_create == []
        mock_load.assert_awaited_once()
        assert mock_fill.call_args.args[2] is goal

    @pytest.mark.asyncio
    async def test_checked_extend_with_invalid_id_falls_back_to_matching(self, mock_db):
        suggestion = SuggestedGoal(title="Hire a designer", extends_goal_id=uuid7())
        pool_patch, embed_patch = _patches([_pool_goal()], [BASE, _vector(0.2)])  # no match -> create
        with patch(f"{MODULE}._load_open_goal", new=AsyncMock(return_value=None)), pool_patch, embed_patch:
            to_create = await onboarding.resolve_checked_suggestions(mock_db, uuid7(), [suggestion])
        assert to_create == [suggestion]

    @pytest.mark.asyncio
    async def test_extend_cannot_overwrite_a_sticky_field(self, mock_db):
        goal = _pool_goal(description_manually_set=True)  # user set the description by hand
        suggestion = SuggestedGoal(title="Raise the seed round", description="new blurb", extends_goal_id=goal["id"])
        mock_crud = MagicMock(update=AsyncMock())
        with (
            patch(f"{MODULE}._load_open_goal", new=AsyncMock(return_value=goal)),
            patch.object(dedup, "crud_goals", mock_crud),  # real fill_blanks, watch its write
        ):
            to_create = await onboarding.resolve_checked_suggestions(mock_db, uuid7(), [suggestion])
        assert to_create == []
        mock_crud.update.assert_not_called()  # sticky description + no other blank -> nothing written

    @pytest.mark.asyncio
    async def test_open_match_without_extend_fills_blanks_and_is_not_created(self, mock_db):
        existing = _pool_goal()
        suggestion = SuggestedGoal(title="Raise the seed round", description="$1.5M", horizon="short_term")
        mock_crud = MagicMock(update=AsyncMock())
        pool_patch, embed_patch = _patches([existing], [BASE, _vector(0.9)])
        with pool_patch, embed_patch, patch.object(dedup, "crud_goals", mock_crud):
            to_create = await onboarding.resolve_checked_suggestions(mock_db, uuid7(), [suggestion])

        assert to_create == []
        assert mock_crud.update.call_args.kwargs["object"] == {"description": "$1.5M", "horizon": "short_term"}

    @pytest.mark.asyncio
    async def test_no_match_is_created(self, mock_db):
        suggestion = SuggestedGoal(title="Hire a designer")
        pool_patch, embed_patch = _patches([_pool_goal()], [BASE, _vector(0.2)])
        with pool_patch, embed_patch:
            assert await onboarding.resolve_checked_suggestions(mock_db, uuid7(), [suggestion]) == [suggestion]

    @pytest.mark.asyncio
    async def test_nothing_checked_does_nothing(self, mock_db):
        with patch(f"{MODULE}.load_dedup_pool", new=AsyncMock()) as mock_pool:
            assert await onboarding.resolve_checked_suggestions(mock_db, uuid7(), []) == []
        mock_pool.assert_not_called()
