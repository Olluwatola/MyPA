"""Tests call_goal_synthesis_llm by mocking `llm_service.complete` (run_with_validation_
retry's actual dependency) — same convention as test_llm_extraction.py — and the
cluster-then-synthesize orchestrator by mocking embed_texts / clamp_item / the LLM call."""

import math
from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.llm import service as llm_service_module
from src.app.core.llm.onboarding_synthesis import (
    _cluster,
    call_goal_synthesis_llm,
    synthesize_onboarding_goals,
)
from src.app.core.llm.provider import LlmCompletionResult, LlmUsage
from src.app.core.llm.service import LlmService
from src.app.schemas.goal import GoalSynthesisResult, SynthesisGoal

MODULE = "src.app.core.llm.onboarding_synthesis"
VALID_SYNTHESIS_JSON = (
    '{"suggested_goals": [{"title": "Finish the Q3 report", "description": null, "horizon": "short_term"}]}'
)


def _vector(similarity_to_base: float) -> list[float]:
    """A 2D unit vector whose cosine similarity to [1, 0] is `similarity_to_base`."""
    return [similarity_to_base, math.sqrt(1 - similarity_to_base**2)]


def _fake_service() -> AsyncMock:
    service = AsyncMock(spec=LlmService)
    service.complete = AsyncMock(
        return_value=LlmCompletionResult(
            text=VALID_SYNTHESIS_JSON,
            model="fake",
            provider="fake",
            usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
        )
    )
    return service


class TestCallGoalSynthesisLlm:
    @pytest.mark.asyncio
    async def test_calls_medium_tier_and_parses_result(self):
        service = _fake_service()
        with patch.object(llm_service_module, "llm_service", service):
            result = await call_goal_synthesis_llm(uuid7(), [("email", "Recurring thread about the Q3 report")], [])

        assert result.suggested_goals[0].title == "Finish the Q3 report"
        assert service.complete.call_args.kwargs["tier"] == "medium"

    @pytest.mark.asyncio
    async def test_injects_open_goals_into_the_prompt(self):
        service = _fake_service()
        goals = [{"id": uuid7(), "title": "Launch ClientPal", "horizon": "short_term"}]
        with patch.object(llm_service_module, "llm_service", service):
            await call_goal_synthesis_llm(uuid7(), [("email", "s")], goals)

        user_content = service.complete.call_args.kwargs["messages"][-1].content
        assert "existing goals" in user_content
        assert "Launch ClientPal" in user_content

    @pytest.mark.asyncio
    async def test_raises_if_llm_service_not_initialized(self):
        with patch.object(llm_service_module, "llm_service", None):
            with pytest.raises(AssertionError):
                await call_goal_synthesis_llm(uuid7(), [("email", "some summary")], [])


class TestCluster:
    def test_similar_items_group_together_dissimilar_split(self):
        # two near-identical vectors + one orthogonal one, threshold 0.85.
        clusters = _cluster([_vector(1.0), _vector(0.99), _vector(0.0)], 0.85)
        assert sorted(len(c) for c in clusters) == [1, 2]


class TestSynthesizeOnboardingGoals:
    @pytest.mark.asyncio
    async def test_related_items_cluster_and_yield_a_goal(self):
        summaries = [("email", "Q3 report thread"), ("calendar", "Q3 report review meeting")]
        with (
            patch(f"{MODULE}.clamp_item", new=AsyncMock(side_effect=lambda text, uid: text)),
            patch(f"{MODULE}.embed_texts", new=AsyncMock(return_value=[_vector(1.0), _vector(0.99)])),
            patch(
                f"{MODULE}.call_goal_synthesis_llm",
                new=AsyncMock(
                    return_value=GoalSynthesisResult(
                        suggested_goals=[
                            SynthesisGoal(title="Ship Q3 report", items=[1, 2]),
                            SynthesisGoal(title="Rests on one", items=[1, 1, 7]),
                        ]
                    )
                ),
            ) as mock_call,
        ):
            suggestions, calls, cluster_count = await synthesize_onboarding_goals(uuid7(), summaries, [])

        assert [s.title for s in suggestions] == ["Ship Q3 report"]
        assert (calls, cluster_count) == (1, 1)
        assert mock_call.call_args.args[1] == summaries  # the whole cluster reached one call

    @pytest.mark.asyncio
    async def test_singleton_clusters_are_dropped(self):
        summaries = [("email", "unrelated A"), ("calendar", "unrelated B")]
        with (
            patch(f"{MODULE}.clamp_item", new=AsyncMock(side_effect=lambda text, uid: text)),
            patch(f"{MODULE}.embed_texts", new=AsyncMock(return_value=[_vector(1.0), _vector(0.0)])),
            patch(f"{MODULE}.call_goal_synthesis_llm", new=AsyncMock()) as mock_call,
        ):
            suggestions, calls, cluster_count = await synthesize_onboarding_goals(uuid7(), summaries, [])

        assert (suggestions, calls, cluster_count) == ([], 0, 2)
        mock_call.assert_not_called()

    @pytest.mark.asyncio
    async def test_oversized_summary_is_clamped_before_synthesis(self):
        summaries = [("email", "long one"), ("email", "long two")]
        with (
            patch(f"{MODULE}.clamp_item", new=AsyncMock(side_effect=lambda text, uid: f"C:{text}")) as mock_clamp,
            patch(f"{MODULE}.embed_texts", new=AsyncMock(return_value=[_vector(1.0), _vector(0.99)])),
            patch(
                f"{MODULE}.call_goal_synthesis_llm",
                new=AsyncMock(return_value=GoalSynthesisResult(suggested_goals=[])),
            ) as mock_call,
        ):
            await synthesize_onboarding_goals(uuid7(), summaries, [])

        assert mock_clamp.await_count == 2
        # the clamped text (not the raw summary) is what reached the synthesis call
        assert mock_call.call_args.args[1] == [("email", "C:long one"), ("email", "C:long two")]
