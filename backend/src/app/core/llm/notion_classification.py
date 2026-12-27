"""Edit-path classification — one LLM call PER CHANGED BLOCK, a deliberate override of
PRD §6.5 stage 4's own batching (confirmed 2026-09-23, see decisions-log.md): each call's
output covers exactly one block's outcome, at the cost of re-sending full-page context
once per changed block instead of once per page-edit event.

Does NOT reuse `core/llm/extraction.py::run_memory_extraction_pipeline`/
`call_extraction_llm` — Notion classification needs whole-page context, a three-way
outcome, multi-item resolution per block, and an anchored re-classification mode none of
that single-item interface supports. Still follows the exact same single-shot
structured-output template as `onboarding_synthesis.py` (module-level system prompt +
`*_RESPONSE_FORMAT` + `run_with_validation_retry`) — every LLM call in this feature stays
single-shot, never an agentic tool-calling loop (confirmed 2026-09-23).

Tier `"high"` — matches `extraction.py`'s own choice, since this call drives real
Task/Goal creation.
"""

import json
import uuid as uuid_pkg
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel

from ...schemas.notion_classification import NotionAnchoredClassificationResult, NotionFreshClassificationResult
from ..goals.context import format_goals_for_prompt
from ..notion.client import NotionBlock
from ..privacy.audit import record_pass, record_reinsertion
from ..privacy.redact import Redactor
from . import service
from .provider import LlmMessage, LlmProviderResponseFormat
from .validation_retry import run_with_validation_retry

# The classification prompt + procedure version (D-11): one constant covers both the fresh and
# anchored prompts (and the new-page path, which reuses the fresh classifier) — bump when either
# prompt changes meaningfully. Stored on each ai_decision_log row (§5), not on a Notion table.
# Same single-constant shape as EXTRACTION_PROMPT_VERSION.
NOTION_CLASSIFICATION_PROMPT_VERSION = "notion-classification@2"

# Shared linking rule everywhere the AI creates a Notion task
# (core/goals/context.py::resolve_goal_link decides what's kept).
GOAL_LINK_INSTRUCTIONS = (
    "For a TASK only, if one of the user's listed open goals is clearly what it serves, set goal_ref "
    "to that goal's number and goal_link_confidence honestly; otherwise leave both empty, and never "
    "refer to a goal that isn't listed. For a goal, due_date means its target date."
)

ResultT = TypeVar("ResultT", bound=BaseModel)

FRESH_SYSTEM_PROMPT = (
    "You classify a single block of user-written Notion content for a personal assistant app. "
    "You are given the block's own text plus the full text of the page it lives on, for context "
    "only — extraction is scoped to the target block alone, never to other blocks on the page. "
    "Decide one of three outcomes: 'not_actionable' (not a task/goal at all), 'actionable' (the "
    "block describes one or more concrete tasks or short/long-term goals — a single block can "
    "resolve to more than one item, e.g. 'finish the deck and email the client'), or "
    "'insufficient_context' (the block reads as actionable but can't be attributed to any "
    "specific project/goal even with the full page as context). For each actionable item, infer "
    "urgency and effort_level for tasks, and score confidence honestly — reserve high confidence "
    "(>= 0.7) for unambiguous commitments. " + GOAL_LINK_INSTRUCTIONS
)

ANCHORED_SYSTEM_PROMPT = (
    "You are re-evaluating a single Notion block that has already been extracted into one or more "
    "tracked items (shown to you below with their current title/description). The block's content "
    "has changed since it was last classified. For EACH existing item shown, decide whether the new "
    "text leaves it 'unchanged', 'updated' (and if so, provide the updated fields), or "
    "'no_longer_applies'. You must return exactly one entry per existing item shown — do not omit "
    "or add entries. Separately, decide whether the new text introduces any ADDITIONAL item beyond "
    "what's already linked, and whether — despite the edit — the block's meaning is now unclear "
    "enough to need clarification (insufficient_context=true). Use the full page text only as "
    "background context, never as new blocks to classify. For ADDITIONAL items only: " + GOAL_LINK_INSTRUCTIONS
)

FRESH_RESPONSE_FORMAT = LlmProviderResponseFormat(
    name="classify_notion_block", schema_=NotionFreshClassificationResult.model_json_schema()
)
ANCHORED_RESPONSE_FORMAT = LlmProviderResponseFormat(
    name="reclassify_notion_block", schema_=NotionAnchoredClassificationResult.model_json_schema()
)


def _block_prompt(full_page_text: str, target_block: NotionBlock, redactor: Redactor) -> str:
    """`full_page_text` arrives already masked. Ids stay as they are: a masked UUID fails validation."""
    return (
        f"Full page text (context only):\n{full_page_text}\n\n"
        f"Target block (id={target_block.id}, type={target_block.type}):\n"
        f"{redactor.redact(target_block.plain_text)}"
    )


def open_goals_prompt(open_goals: list[dict[str, Any]]) -> str:
    """The numbered open-goal block appended to a Notion prompt, or "" when there are none."""
    return f"\n\nThe user's open goals:\n{format_goals_for_prompt(open_goals)}" if open_goals else ""


async def _classify(
    user_id: uuid_pkg.UUID,
    redactor: Redactor,
    system: str,
    content: str,
    response_format: LlmProviderResponseFormat,
    validate: Callable[[str], ResultT],
) -> ResultT:
    """One de-identified call: real values are back in every string of the result."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    await record_pass(redactor, content, user_id=user_id, call_type="notion_classification", source_type="notion")
    system += " Text like <<PERSON_1>> stands for a hidden value: copy it exactly."
    if redactor.own_tokens:
        system += f" The user themselves is {', '.join(redactor.own_tokens)}."
    result = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="high",
        messages=[LlmMessage(role="system", content=system), LlmMessage(role="user", content=content)],
        response_format=response_format,
        validate=validate,
        user_id=user_id,
        call_type="notion_classification",
    )
    restored = type(result).model_validate(redactor.restore_deep(result.model_dump(mode="json")))
    await record_reinsertion(redactor, user_id=user_id, call_type="notion_classification", source_type="notion")
    return restored


async def classify_fresh_block(
    user_id: uuid_pkg.UUID,
    full_page_text: str,
    target_block: NotionBlock,
    open_goals: list[dict[str, Any]],
    redactor: Redactor,
) -> NotionFreshClassificationResult:
    content = _block_prompt(full_page_text, target_block, redactor) + redactor.redact(open_goals_prompt(open_goals))
    return await _classify(
        user_id,
        redactor,
        FRESH_SYSTEM_PROMPT,
        content,
        FRESH_RESPONSE_FORMAT,
        NotionFreshClassificationResult.model_validate_json,
    )


async def reclassify_anchored_block(
    user_id: uuid_pkg.UUID,
    full_page_text: str,
    target_block: NotionBlock,
    existing_items: list[dict[str, Any]],
    open_goals: list[dict[str, Any]],
    redactor: Redactor,
) -> NotionAnchoredClassificationResult:
    masked_items = [
        {
            **item,
            "title": redactor.redact(item["title"]),
            "description": redactor.redact(item["description"]) if item.get("description") else None,
        }
        for item in existing_items
    ]
    content = (
        f"{_block_prompt(full_page_text, target_block, redactor)}\n\n"
        f"Currently-linked items for this block:\n{json.dumps(masked_items, default=str, ensure_ascii=False)}"
        f"{redactor.redact(open_goals_prompt(open_goals))}"
    )
    return await _classify(
        user_id,
        redactor,
        ANCHORED_SYSTEM_PROMPT,
        content,
        ANCHORED_RESPONSE_FORMAT,
        NotionAnchoredClassificationResult.model_validate_json,
    )
