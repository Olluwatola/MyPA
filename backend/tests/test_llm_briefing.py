"""Unit tests for core/llm/briefing.py (tier, tool schema, prompt text) and
core/briefing/compose.py (option ids, the Telegram/plain text, the empty-day text) — part of
required proof (i) quiet days get a short briefing."""

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from uuid6 import uuid7

from src.app.core.briefing.compose import EMPTY_DAY_TEXT, compose_briefing
from src.app.core.briefing.inputs import BriefingInputs
from src.app.core.llm import briefing
from src.app.core.llm.provider import LlmCompletionResult, LlmUsage
from src.app.schemas.briefing import BriefingDirectionDraft, BriefingDraft
from src.app.schemas.message import CalendarEventSnapshot, SourceRef, WhatChangedItem

LAGOS = ZoneInfo("Africa/Lagos")
NOW = datetime(2026, 10, 7, 7, 0, tzinfo=LAGOS)


def _inputs(**overrides) -> BriefingInputs:
    fields = {
        "local_now": NOW,
        "changes_since": datetime(2026, 10, 6, 6, 0, tzinfo=UTC),
        "change_records": [{"source_type": "email", "summary": "Sarah asked for the proposal by Friday."}],
        "tasks_created": [{"id": "t-contract", "title": "Send John the contract", "source": "email"}],
        "tasks_done": [{"id": "t-flights", "title": "Book flights", "source": "manual"}],
        "goals_created": [],
        "goals_done": [],
        "calendar_status": "ok",
        "calendar": [
            CalendarEventSnapshot(
                id="e-acme",
                title="Call with Acme",
                start=datetime(2026, 10, 7, 11, 0, tzinfo=LAGOS),
                end=datetime(2026, 10, 7, 12, 0, tzinfo=LAGOS),
            ),
            CalendarEventSnapshot(id="e-holiday", title="Public holiday", all_day=True),
        ],
        "open_tasks": [
            {
                "id": "t-invoice",
                "title": "Send invoice",
                "due_date": date(2026, 10, 5),
                "urgency": "high",
                "effort_level": "light_focus",
                "goal_title": "Grow revenue",
            },
            {
                "id": "t-intro",
                "title": "Finish proposal intro",
                "due_date": date(2026, 10, 7),
                "urgency": "medium",
                "effort_level": "deep_focus",
                "goal_title": None,
            },
            {"id": "t-inbox", "title": "Clean up inbox", "due_date": None, "urgency": "low",
             "effort_level": None, "goal_title": None},
        ],  # fmt: skip
        "open_tasks_not_shown": 12,
        "goal_activity": [
            {
                "id": "g-marathon",
                "title": "Run a marathon",
                "horizon": "long_term",
                "done_recent": 0,
                "open_count": 1,
                "days_since_activity": 23,
            }
        ],  # fmt: skip
    }
    return BriefingInputs(**(fields | overrides))


def _draft(n: int = 3) -> BriefingDraft:
    labels = ["Deadline first", "Momentum first", "Revenue first"]
    return BriefingDraft(
        what_changed=[WhatChangedItem(text="Sarah wants the proposal by Friday.")],
        directions=[
            BriefingDirectionDraft(label=label, detail=f"Do the {label.lower()} thing.") for label in labels[:n]
        ],
    )


class TestBriefingDraftSchema:
    def test_two_to_three_directions(self):
        schema = BriefingDraft.model_json_schema()
        assert schema["properties"]["directions"]["minItems"] == 2
        assert schema["properties"]["directions"]["maxItems"] == 3
        with pytest.raises(ValidationError):
            _draft(1)
        with pytest.raises(ValidationError):
            BriefingDraft(what_changed=[], directions=_draft(3).directions * 2)

    def test_at_most_five_change_bullets(self):
        with pytest.raises(ValidationError):
            BriefingDraft(what_changed=[WhatChangedItem(text="x")] * 6, directions=_draft(2).directions)


class TestFormatBriefingPrompt:
    def test_sections_and_local_times(self):
        prompt = briefing.format_briefing_prompt(_inputs())
        assert "Today is Wednesday 7 October 2026. It is 07:00 in the user's time zone (Africa/Lagos)." in prompt
        assert "Changes since Tue 6 Oct, 07:00:" in prompt  # 06:00 UTC = 07:00 Lagos
        assert "- [email] Sarah asked for the proposal by Friday." in prompt
        assert "- [task:t-contract] New task (from email): Send John the contract" in prompt
        assert "- [task:t-flights] Task done: Book flights" in prompt
        assert "- [event:e-acme] 11:00–12:00 Call with Acme" in prompt
        assert "- [event:e-holiday] All day: Public holiday" in prompt
        assert (
            "- [task:t-invoice] OVERDUE (due Mon 5 Oct): Send invoice — "
            "urgency high, effort light focus, goal: Grow revenue" in prompt
        )
        assert "- [task:t-intro] Due today: Finish proposal intro — urgency medium, effort deep focus" in prompt
        assert "- [task:t-inbox] No due date: Clean up inbox — urgency low" in prompt
        assert "- …and 12 more open tasks not shown." in prompt
        assert "- [goal:g-marathon] Run a marathon (long term): 0 tasks done in the last 7 days, 1 open, " in prompt

    @pytest.mark.parametrize(
        ("status", "line"),
        [("failed", "- Calendar: couldn't be read today."), ("not_connected", "- Calendar: not connected.")],
    )
    def test_calendar_problems_are_spelled_out(self, status, line):
        prompt = briefing.format_briefing_prompt(_inputs(calendar_status=status, calendar=[]))
        assert line in prompt

    def test_empty_sections_say_none(self):
        prompt = briefing.format_briefing_prompt(
            _inputs(change_records=[], tasks_created=[], tasks_done=[], open_tasks=[], open_tasks_not_shown=0,
                    goal_activity=[], calendar=[])
        )  # fmt: skip
        assert prompt.count("- none") == 3
        assert "- nothing scheduled" in prompt

    def test_system_prompt_rules(self):
        assert "Urgency is one input, not the ranking" in briefing.SYSTEM_PROMPT
        assert "Don't ask the user a question" in briefing.SYSTEM_PROMPT
        assert "don't say the day is free" in briefing.SYSTEM_PROMPT

    def test_preferences_and_corrections_are_injected(self):
        prompt = briefing.format_briefing_prompt(
            _inputs(),
            preferences=["mornings for deep work"],
            corrections=["deadlines first", "stop surfacing standups"],
        )
        assert "How the user likes to work (learned preferences):" in prompt
        assert "- mornings for deep work" in prompt
        assert "Corrections the user has given on past briefings (follow these):" in prompt
        assert "- deadlines first" in prompt and "- stop surfacing standups" in prompt

    def test_no_learning_sections_when_empty(self):
        prompt = briefing.format_briefing_prompt(_inputs())
        assert "learned preferences" not in prompt
        assert "Corrections the user has given" not in prompt


class TestCallBriefingLlm:
    @pytest.mark.asyncio
    async def test_uses_high_tier_and_the_tool_schema(self):
        completion = LlmCompletionResult(
            text=_draft().model_dump_json(),
            model="m",
            provider="p",
            usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
        )
        llm = MagicMock()
        llm.complete = AsyncMock(return_value=completion)
        with patch("src.app.core.llm.briefing.service.llm_service", llm):
            draft = await briefing.call_briefing_llm(uuid7(), _inputs())
        kwargs = llm.complete.call_args.kwargs
        assert kwargs["tier"] == "high"
        assert kwargs["response_format"].name == "write_morning_briefing"
        assert len(draft.directions) == 3


class TestGroundSourceRefs:
    """§3 grounding: a ref to an id not passed into the call is dropped; valid refs pass through."""

    def test_invented_refs_dropped_valid_kept(self):
        draft = BriefingDraft(
            what_changed=[
                WhatChangedItem(
                    text="x",
                    source_refs=[SourceRef(kind="task", id="t-invoice"), SourceRef(kind="task", id="made-up")],
                )
            ],
            directions=[
                BriefingDirectionDraft(
                    label="Deadline first",
                    detail="start the invoice",
                    source_refs=[SourceRef(kind="event", id="e-acme"), SourceRef(kind="goal", id="ghost-goal")],
                ),
                BriefingDirectionDraft(label="Momentum first", detail="keep going"),
            ],
        )
        grounded = briefing.ground_source_refs(draft, _inputs())
        assert [r.id for r in grounded.what_changed[0].source_refs] == ["t-invoice"]  # made-up task dropped
        assert [r.id for r in grounded.directions[0].source_refs] == ["e-acme"]  # ghost goal dropped

    def test_wrong_kind_for_a_real_id_is_dropped(self):
        # t-invoice is a real TASK id, but cited as a goal -> not in the goal allow-list -> dropped.
        draft = BriefingDraft(
            what_changed=[WhatChangedItem(text="x", source_refs=[SourceRef(kind="goal", id="t-invoice")])],
            directions=_draft(2).directions,
        )
        grounded = briefing.ground_source_refs(draft, _inputs())
        assert grounded.what_changed[0].source_refs == []


class TestReflectBriefing:
    @pytest.mark.asyncio
    async def test_reflection_revises_and_regrounds(self):
        # The reflection returns a revised draft that cites a made-up task id; grounding must drop it.
        revised = BriefingDraft(
            what_changed=[WhatChangedItem(text="revised", source_refs=[SourceRef(kind="task", id="made-up")])],
            directions=_draft(2).directions,
        )
        completion = LlmCompletionResult(
            text=revised.model_dump_json(), model="m", provider="p",
            usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
        )  # fmt: skip
        llm = MagicMock()
        llm.complete = AsyncMock(return_value=completion)
        with patch("src.app.core.llm.briefing.service.llm_service", llm):
            out = await briefing.reflect_briefing(uuid7(), _inputs(), _draft())

        assert out.what_changed[0].text == "revised"
        assert out.what_changed[0].source_refs == []  # invented ref dropped by grounding
        # Draft fed back for self-critique: 4 messages (system, facts, assistant draft, reflection).
        assert len(llm.complete.call_args.kwargs["messages"]) == 4


class TestClassifyBriefingCorrection:
    @pytest.mark.asyncio
    async def test_returns_the_correction_text_when_flagged(self):
        completion = LlmCompletionResult(
            text='{"is_correction": true, "correction": "lead with deadlines"}', model="m", provider="p",
            usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
        )  # fmt: skip
        llm = MagicMock()
        llm.complete = AsyncMock(return_value=completion)
        with patch("src.app.core.llm.briefing.service.llm_service", llm):
            out = await briefing.classify_briefing_correction(uuid7(), "ugh, deadlines first please")
        assert out == "lead with deadlines"
        assert llm.complete.call_args.kwargs["tier"] == "low"  # cheap classify

    @pytest.mark.asyncio
    async def test_non_correction_returns_none(self):
        completion = LlmCompletionResult(
            text='{"is_correction": false, "correction": null}', model="m", provider="p",
            usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
        )  # fmt: skip
        llm = MagicMock()
        llm.complete = AsyncMock(return_value=completion)
        with patch("src.app.core.llm.briefing.service.llm_service", llm):
            assert await briefing.classify_briefing_correction(uuid7(), "I'll do the gym first") is None


class TestComposeBriefing:
    def test_option_ids_and_text(self):
        content, payload, options = compose_briefing(_inputs(), _draft())
        assert [o.id for o in options] == ["1", "2", "3"]
        assert options[1].label == "Momentum first"
        assert content.startswith("Your briefing for Wednesday 7 October 2026\n\nWhat changed\n• Sarah wants")
        assert "Directions for today\n1. Deadline first — Do the deadline first thing." in content
        assert content.endswith("Tap one, or reply with your own plan.")
        assert payload.quiet_day is False
        assert payload.calendar[0].title == "Call with Acme"

    def test_quiet_day_with_no_changes(self):
        """(i) quiet but not empty: still directions, no "What changed" block."""
        draft = BriefingDraft(what_changed=[], directions=_draft(2).directions)
        content, payload, options = compose_briefing(_inputs(), draft)
        assert payload.quiet_day is True
        assert "What changed" not in content
        assert len(options) == 2

    def test_empty_day_is_a_fixed_short_text(self):
        """(i)"""
        content, payload, options = compose_briefing(_inputs(), None)
        assert content == f"Your briefing for Wednesday 7 October 2026\n\n{EMPTY_DAY_TEXT}"
        assert options is None
        assert payload.quiet_day is True and payload.what_changed == []
