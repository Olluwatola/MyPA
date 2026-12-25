"""The second call of a chat extraction pass (1.16, Mem0-style): is each new memory new, a change to a
stored one, a retraction of one, or already known? The model only picks from the numbered list it is
shown; anything else it returns falls back to `add`, which destroys nothing."""

import uuid as uuid_pkg
from typing import Literal

from pydantic import BaseModel, Field

from ..privacy.audit import record_pass
from ..privacy.redact import Redactor
from . import service
from .provider import LlmMessage, LlmProviderResponseFormat
from .validation_retry import run_with_validation_retry

Action = Literal["add", "update", "delete", "none"]


class MemoryVerdict(BaseModel):
    item: int
    action: Action
    memory: int | None = Field(
        description="For update and delete: the number of the stored memory it applies to, taken from that "
        "item's list. null for add and none."
    )


class MemoryVerdicts(BaseModel):
    verdicts: list[MemoryVerdict]


SYSTEM_PROMPT = (
    "You keep a personal assistant's memory of its user accurate. Each new item below comes with the stored "
    "memories closest to it, numbered. The new item is the user's latest word, so it wins over a stored one. "
    "For every new item, first ask: is a listed memory about the same thing as the new item?\n"
    "- update: yes, and they differ. The new one corrects, changes or adds to it, so both should not be kept. "
    "Stored 'likes tea', new 'prefers coffee now'. Stored 'works at Acme', new 'has left Acme'. Set `memory`.\n"
    "- delete: yes, and the new item only says to forget it ('that's no longer true'), with nothing worth "
    "keeping in itself. Set `memory`.\n"
    "- none: yes, and it says nothing new.\n"
    "- add: no. It is a different subject or a separate thing (a Q1 report and a Q2 report are two things).\n"
    "Return one verdict per new item. Text like <<PERSON_1>> stands for a hidden value."
)

RESPONSE_FORMAT = LlmProviderResponseFormat(name="judge_memories", schema_=MemoryVerdicts.model_json_schema())


async def judge_memories(
    user_id: uuid_pkg.UUID, items: list[tuple[str, list[str]]], redactor: Redactor | None = None
) -> list[tuple[Action, int | None]]:
    """`items` is (new memory, stored candidates). Returns (action, index into that item's candidates)
    per item; the index is set only for `update` and `delete`."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    redactor = redactor or Redactor()
    blocks = []
    for number, (new, stored) in enumerate(items, start=1):
        lines = [f"New item {number}: {new}"] + [
            f"  Stored memory {i}: {text}" for i, text in enumerate(stored, start=1)
        ]
        blocks.append("\n".join(lines))
    masked = redactor.redact("\n\n".join(blocks))
    await record_pass(redactor, masked, user_id=user_id, call_type="memory_judge", source_type="conversation")

    result = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="medium",
        messages=[LlmMessage(role="system", content=SYSTEM_PROMPT), LlmMessage(role="user", content=masked)],
        response_format=RESPONSE_FORMAT,
        validate=MemoryVerdicts.model_validate_json,
        user_id=user_id,
        call_type="memory_judge",
        enforce_cap=False,  # the pass already started; finish it
    )

    by_item = {verdict.item: verdict for verdict in result.verdicts}
    judged: list[tuple[Action, int | None]] = []
    for number, (_, stored) in enumerate(items, start=1):
        verdict = by_item.get(number)
        if verdict is None:
            judged.append(("add", None))
        elif verdict.action in ("add", "none"):
            judged.append((verdict.action, None))
        elif verdict.memory is not None and 1 <= verdict.memory <= len(stored):
            judged.append((verdict.action, verdict.memory - 1))
        else:
            judged.append(("add", None))  # pointed at a memory that wasn't shown
    return judged
