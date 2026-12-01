"""Turns the gathered inputs + the AI's draft into the briefing's feed row: plain-text
`content` (also the Telegram text — the Telegram client sends no `parse_mode`), the typed
`payload`, and the options. Pure functions, so they're tested without mocks."""

from ...schemas.briefing import BriefingDraft
from ...schemas.message import BriefingPayload, FeedOption
from ..llm.briefing import format_day
from .inputs import BriefingInputs

EMPTY_DAY_TEXT = "Nothing new since your last briefing, and nothing on your calendar today. Enjoy the quiet day."


def compose_briefing(
    inputs: BriefingInputs, draft: BriefingDraft | None
) -> tuple[str, BriefingPayload, list[FeedOption] | None]:
    """`draft` is None on an empty day (no LLM call): a fixed short text and no buttons.
    Option ids are "1", "2", "3" in the AI's order — given here, never by the AI."""
    what_changed = draft.what_changed if draft else []
    payload = BriefingPayload(
        what_changed=what_changed,
        quiet_day=draft is None or not what_changed,
        changes_since=inputs.changes_since,
        calendar_status=inputs.calendar_status,
        calendar=inputs.calendar,
    )
    # "Your briefing for …" rather than "Good morning": a catch-up can arrive in the evening.
    heading = f"Your briefing for {format_day(inputs.local_now.date())}"
    if draft is None:
        return f"{heading}\n\n{EMPTY_DAY_TEXT}", payload, None

    options = [
        FeedOption(id=str(number), label=direction.label, detail=direction.detail, source_refs=direction.source_refs)
        for number, direction in enumerate(draft.directions, start=1)
    ]
    parts = [heading]
    if what_changed:
        parts.append("What changed\n" + "\n".join(f"• {item.text}" for item in what_changed))
    parts.append("Directions for today\n" + "\n".join(f"{o.id}. {o.label} — {o.detail}" for o in options))
    parts.append("Tap one, or reply with your own plan.")
    return "\n\n".join(parts), payload, options
