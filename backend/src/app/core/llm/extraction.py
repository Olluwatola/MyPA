"""The memory-extraction pipeline orchestrator.

Extraction uses the `high` tier — matches the reference's own choice for its closest
analog (per-chunk knowledge extraction), and MyPA's extraction accuracy directly drives
real task and goal creation, so it warrants the best-available tier by default.
"""

import uuid as uuid_pkg
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_embeddings import crud_embeddings
from ...crud.crud_goals import crud_goals
from ...crud.crud_memory_extraction_records import crud_memory_extraction_records
from ...crud.crud_tasks import crud_tasks
from ...crud.crud_users import crud_users
from ...models.memory_extraction_record import MemoryExtractionRecord
from ...schemas.embedding import EmbeddingCreate
from ...schemas.goal import GoalCreateInternal
from ...schemas.item_origin import ItemOrigin
from ...schemas.memory_extraction_record import (
    ExtractedPreference,
    MemoryExtractionRecordCreate,
    MemoryExtractionRecordRead,
    MemoryExtractionResult,
)
from ...schemas.task import TaskCreateInternal
from ..briefing.schedule import format_moment, user_zone
from ..config import settings
from ..goals.context import format_goals_for_prompt, load_open_goals, resolve_goal_link
from ..integrations.gmail import Recipients, recipient_role
from ..items.dedup import goal_dedup_spec, resolve_candidates, task_dedup_spec
from ..logger import logging
from ..privacy.audit import record_pass, record_reinsertion
from ..privacy.redact import Redactor
from . import service
from .embedding_model import embed_text, embed_texts
from .memory_judge import judge_memories
from .provider import LlmMessage, LlmProviderResponseFormat
from .retrieval import search_similar_memories
from .similarity import cosine_similarity
from .validation_retry import run_with_validation_retry

logger = logging.getLogger(__name__)

# The extraction prompt + procedure version (engine-1 fix 7 / D-11): bump when SYSTEM_PROMPT, the
# extraction schema, or the pipeline's promotion rules change meaningfully, so every stored
# `memory_extraction_record` (and the engine's ai_decision_log row) traces to the exact behaviour
# that produced it. Mirrors AGENT_PROMPT_VERSION in core/llm/chat.py.
EXTRACTION_PROMPT_VERSION = "extraction@4"

# Goals are auto-created only from chat and email — never calendar (decisions-log.md
# 2026-09-24), and never from `POST /memory/ingest` with `source_type="notion"` (Notion
# goals come only through core/notion/persistence.py).
GOAL_SOURCE_TYPES = ("conversation", "email")

SYSTEM_PROMPT = (
    "You extract structured memory from one piece of content for the user's personal assistant app. "
    "Keep only what is worth remembering later. Returning nothing is normal and correct.\n"
    "- preferences: a lasting statement by the user about how they like things or want the assistant to "
    "behave ('no meetings before 10', 'keep briefings short'). Only from what the user said themselves in a "
    "chat, never from email, calendar or assistant text.\n"
    "- facts: a lasting fact about the user's life or the people in it ('the user's sister lives in Leeds', "
    "'the user is allergic to nuts', 'the user's flight is confirmed for 5 January'), one self-contained "
    "sentence each. Never repeat a preference or a task as a fact.\n"
    "- Not memories: greetings, thanks, questions, moods ('I'm tired today'), one-off requests about the "
    "current conversation, marketing, sign-in codes, automated notices, and anything the assistant said. "
    "Commitments are tasks or goals, not facts.\n"
    "- A request addressed to another person is never the user's task or goal. Set asks_user on each task and "
    "goal: true only if it asks the user themselves, by name or as part of a group they are in.\n"
    "- If part of the content is marked as already processed, use it only to understand the new part: extract "
    "nothing from it, and only from what the user said in the new part.\n"
    "A bare yes or 'do that' to something in the already processed part is nothing new: no task, goal or fact.\n"
    "Score each candidate task's confidence honestly: reserve high confidence (>= 0.7) for unambiguous "
    "commitments with a clear owner or due date; use lower confidence for vague or possibly-not-actionable "
    "mentions. Score each goal's confidence the same honest way: reserve >= 0.7 for a clearly stated, lasting "
    "aim the user holds, not a passing remark; set a goal's target_date only if a real date is stated. If the "
    "user's open goals are listed, do not extract a goal that is already on that list, and for each task set "
    "goal_ref to the number of the listed goal it clearly serves, with an honest goal_link_confidence; leave "
    "both empty if you're unsure, and never refer to a goal that isn't listed. For each task and goal, set "
    "evidence to the shortest verbatim phrase from the content that makes it one (200 characters at most)."
)

_SCHEMA = MemoryExtractionResult.model_json_schema()
# Required of the model (a cc'd candidate is dropped on it), optional for rows stored before 1.18.
for _name in ("ExtractedTaskCandidate", "ExtractedGoal"):
    _SCHEMA["$defs"][_name]["required"].append("asks_user")

EXTRACTION_RESPONSE_FORMAT = LlmProviderResponseFormat(name="record_memory_extraction", schema_=_SCHEMA)

_ROLE_LINES = {
    "to": "The user is in the To line of this email.",
    "cc": (
        "The user is only copied (Cc) on this email. A request to everyone, the whole team or all on the email "
        "still asks them: extract it with asks_user true."
    ),
    "neither": "The user is in neither To nor Cc of this email (a mailing list or Bcc).",
}


@dataclass
class ExtractionOutcome:
    """What one pipeline run saved and did — the caller's audit rows are built from this."""

    records: list[dict[str, Any]] = field(default_factory=list)  # empty when nothing was worth keeping
    facts: int = 0
    preferences: int = 0
    tasks: int = 0
    goals: int = 0
    verdicts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(("add", "update", "delete", "none"), 0))
    superseded_ids: list[str] = field(default_factory=list)
    judged: bool = False
    dropped: dict[str, int] = field(default_factory=lambda: {"dropped_cc": 0, "dropped_handled": 0})

    def audit_counts(self) -> dict[str, int]:
        """Counts only, for `ai_decision_log`."""
        return {
            "facts_found": self.facts,
            "preferences_found": self.preferences,
            "tasks_found": self.tasks,
            "goals_found": self.goals,
            **self.dropped,
        }


async def drop_gated(
    result: MemoryExtractionResult, role: str | None, handled: list[tuple[str, str]]
) -> dict[str, int]:
    """Removes, in place, what must not become the user's item: on a cc'd email, what doesn't ask
    them; in chat, what the assistant already dealt with. `handled` is (user turn text, title): a
    candidate goes only if its evidence is in that turn AND its title is close, so a second request
    in the same message survives."""
    dropped = {"dropped_cc": 0, "dropped_handled": 0}

    def norm(text: str) -> str:
        return " ".join(text.casefold().split())

    vectors = await embed_texts([title for _, title in handled]) if handled and (result.tasks or result.goals) else []

    async def already(item: Any) -> bool:
        turns = [i for i, (turn, _) in enumerate(handled) if item.evidence and norm(item.evidence) in norm(turn)]
        if not turns:
            return False
        vector = (await embed_texts([item.title]))[0]
        return any(cosine_similarity(vector, vectors[i]) >= settings.HANDLED_TITLE_SIMILARITY for i in turns)

    for kind in ("tasks", "goals"):
        kept = []
        for item in getattr(result, kind):
            if role == "cc" and not item.asks_user:
                dropped["dropped_cc"] += 1
            elif await already(item):
                dropped["dropped_handled"] += 1
            else:
                kept.append(item)
        setattr(result, kind, kept)
    return dropped


async def call_extraction_llm(
    user_id: uuid_pkg.UUID,
    content: str,
    open_goals: list[dict[str, Any]],
    *,
    redactor: Redactor | None = None,
    source_type: str = "conversation",
    sent_at: datetime | None = None,
    header: str = "",
    role: str | None = None,
    handled: list[str] | None = None,
) -> MemoryExtractionResult:
    """The content (and goal titles) go out de-identified; real values are back in every string of the
    returned result."""
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    redactor = redactor or Redactor()
    # Beside the content, not inside it: trimming can't lose it and the item's fingerprint is unchanged.
    if header:
        content = f"{header}\n{content}"
    if handled:
        titles = "\n".join(f"- {title}" for title in handled)
        content = f"{content}\n\nThe assistant already handled these, so do not extract them again:\n{titles}"
    if open_goals:
        content = f"{content}\n\nThe user's open goals:\n{format_goals_for_prompt(open_goals)}"
    masked = redactor.redact(content)
    await record_pass(redactor, masked, user_id=user_id, call_type="extraction", source_type=source_type)

    system = f"{SYSTEM_PROMPT}\nThis content is from: {source_type}."
    if sent_at:  # already in the user's time zone
        system += (
            f"\nThis was sent on {format_moment(sent_at)} in the user's time zone. Resolve relative dates from it. "
            "A date with no year means the next one on or after it. Write absolute dates in facts."
        )
    elif source_type == "conversation":
        system += (
            "\nEach chat turn starts with the date it was sent, in the user's time zone. Resolve relative dates "
            "from that turn's date. A date with no year means the next one on or after it. Write absolute dates "
            "in facts."
        )
    if role:
        system += f"\n{_ROLE_LINES[role]}"
    system += " Text like <<PERSON_1>> stands for a hidden value: copy it exactly."
    if redactor.own_tokens:
        system += f" The user themselves is {', '.join(redactor.own_tokens)}."

    result = await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="high",
        messages=[
            LlmMessage(role="system", content=system),
            LlmMessage(role="user", content=masked),
        ],
        response_format=EXTRACTION_RESPONSE_FORMAT,
        validate=MemoryExtractionResult.model_validate_json,
        user_id=user_id,
        call_type="extraction",
    )
    restored = MemoryExtractionResult.model_validate(redactor.restore_deep(result.model_dump()))
    await record_reinsertion(redactor, user_id=user_id, call_type="extraction", source_type=source_type)
    return restored


async def run_memory_extraction_pipeline(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    source_type: str,
    source_channel: str | None,
    content: str,
    embed: bool = True,
    origin: ItemOrigin | None = None,
    sent_at: datetime | None = None,
    recipients: Recipients | None = None,
    handled: list[tuple[str, str]] | None = None,
) -> ExtractionOutcome:
    """Saves zero, one or many memory rows.

    Chat: one row per fact or preference (each retrievable, replaceable and deletable alone), judged
    against what is already stored, plus one row holding any task/goal candidates. Email and Notion:
    one row, only if there is a task, goal or fact. Calendar: always one row (the briefing and
    onboarding read the line), with a vector only if it has a task, goal or fact.

    `embed=False` skips the embedding step — used by steady-state calendar ingestion (no similarity
    search need for event content, see decisions-log.md).

    `origin` (1.17) is the source each created task/goal points back to; each gets a copy with that
    candidate's own evidence quote and confidence. A near-duplicate that only fills an existing item's
    blanks never touches its origin (`origin` isn't a dedup fillable field), so the first source wins."""
    # Trim overlong input from the START, keeping the most recent tail (engine-1 fix 1 / N-52): a
    # long email can exceed the model's useful window, and the recent end carries the live
    # commitments. The chat pass stays within the budget itself (core/memory/extraction_jobs.py).
    if len(content) > settings.EXTRACTION_MAX_INPUT_CHARS:
        logger.info(
            f"Extraction input trimmed from {len(content)} to {settings.EXTRACTION_MAX_INPUT_CHARS} chars "
            f"(source={source_type})."
        )
        content = content[-settings.EXTRACTION_MAX_INPUT_CHARS :]

    # Loaded before the call: the prompt lists them so the AI can link a task to one.
    open_goals = await load_open_goals(db, user_id)
    user = await crud_users.get(db=db, id=user_id)
    own_name = f"{user.get('first_name') or ''} {user.get('last_name') or ''}".strip() if user else None
    own_emails = [user["email"]] if user and user.get("email") else []
    header, role = "", None
    if recipients:
        own_emails += [recipients.account_address] if recipients.account_address else []
        header = recipients.header()
        role = recipient_role(recipients, own_emails)
    redactor = Redactor(own_name, own_emails, user.get("nicknames") if user else None)
    if sent_at and user:
        sent_at = sent_at.astimezone(user_zone(user["timezone"]))
    handled = handled or []
    result = await call_extraction_llm(
        user_id,
        content,
        open_goals,
        redactor=redactor,
        source_type=source_type,
        sent_at=sent_at,
        header=header,
        role=role,
        handled=list(dict.fromkeys(title for _, title in handled)),
    )
    dropped = await drop_gated(result, role, handled)
    # Preferences go into system prompts, so only the user's own chat may set one: email and event
    # text is other people's.
    if source_type != "conversation":
        result.preferences = []
    if source_type == "notion":  # raw Notion text is never persisted, not even as a quote
        for task in result.tasks:
            task.evidence = None
        for goal in result.goals:
            goal.evidence = None

    # Resolved before the record is written, so the stored `tasks` JSONB shows which
    # links were accepted. Unsure links are never saved (Feature 1.11 will ask).
    for candidate in result.tasks:
        candidate.goal_id = resolve_goal_link(candidate.goal_ref, candidate.goal_link_confidence, open_goals)

    facts = list(dict.fromkeys(fact.strip() for fact in result.facts if fact.strip()))
    preferences = list({p.detail.strip(): p for p in result.preferences if p.detail.strip()}.values())
    outcome = ExtractionOutcome(
        facts=len(facts), preferences=len(preferences), tasks=len(result.tasks), goals=len(result.goals),
        dropped=dropped,
    )

    # (text, preference or None) for each chat memory, then what to do with each.
    items: list[tuple[str, ExtractedPreference | None]] = []
    if source_type == "conversation":
        items = [(fact, None) for fact in facts]
        items += [(p.detail.strip(), p) for p in preferences if p.detail.strip() not in facts]
    verdicts = await _judge(db, user_id, [text for text, _ in items], redactor, outcome)

    # One transaction for every write below (all `commit=False`, one `db.commit()` at the
    # end) — otherwise a failure partway through (e.g. the 2nd of 3 task creates) would
    # leave earlier writes permanently committed while the caller sees the call as failed.
    try:
        for (text, preference), (action, old_id) in zip(items, verdicts, strict=True):
            outcome.verdicts[action] += 1
            new_id = None
            if action in ("add", "update"):
                row = await _create_record(
                    db,
                    user_id,
                    source_type,
                    source_channel,
                    summary=text,
                    embed=embed,
                    preferences=[preference] if preference else [],
                )
                outcome.records.append(row)
                new_id = row["id"]
            if old_id is not None:
                await db.execute(
                    update(MemoryExtractionRecord)
                    .where(MemoryExtractionRecord.id == old_id, MemoryExtractionRecord.user_id == user_id)
                    .values(superseded_at=datetime.now(UTC), superseded_by=new_id)
                )
                outcome.superseded_ids.append(str(old_id))

        record_id = None
        has_content = bool(result.tasks or result.goals or facts)
        holds_row = bool(result.tasks or result.goals) if source_type == "conversation" else has_content
        if holds_row or source_type == "calendar":
            record = await _create_record(
                db,
                user_id,
                source_type,
                source_channel,
                summary=result.summary,
                embed=embed and has_content,
                entities=result.entities,
                relationships=result.relationships,
                goals=result.goals,
                tasks=result.tasks,
            )
            outcome.records.insert(0, record)
            record_id = record["id"]

        # Low/medium-confidence candidates are not silently dropped or auto-created — they
        # stay only in the persisted record's `tasks`/`goals` JSONB above; nothing promotes
        # them to a real row yet (no interrupt/confirm mechanism exists — Feature 1.11,
        # later). Confident ones go through near-duplicate dedup first (core/items/dedup.py),
        # whose fill-blank updates join this same transaction.
        goals_promoted = 0
        if source_type in GOAL_SOURCE_TYPES:
            confident_goals = [goal for goal in result.goals if goal.confidence >= settings.CONFIDENCE_THRESHOLD]
            resolved_goals = await resolve_candidates(db, goal_dedup_spec(), user_id, confident_goals)
            goals_promoted = len(resolved_goals)
            for goal in resolved_goals:
                await crud_goals.create(
                    db=db,
                    object=GoalCreateInternal(
                        user_id=user_id,
                        title=goal.title,
                        description=goal.description,
                        horizon=goal.horizon,
                        target_date=goal.target_date,
                        source=source_type,  # type: ignore[arg-type]
                        memory_record_id=record_id,
                        origin=_candidate_origin(origin, goal.evidence, goal.confidence),
                    ),
                    commit=False,
                )

        confident = [candidate for candidate in result.tasks if candidate.confidence >= settings.CONFIDENCE_THRESHOLD]
        resolved_tasks = await resolve_candidates(db, task_dedup_spec(), user_id, confident)
        for candidate in resolved_tasks:
            await crud_tasks.create(
                db=db,
                object=TaskCreateInternal(
                    user_id=user_id,
                    title=candidate.title,
                    description=candidate.description,
                    due_date=candidate.due_date,
                    urgency=candidate.urgency,
                    effort_level=candidate.effort_level,
                    source=source_type,  # type: ignore[arg-type]
                    memory_record_id=record_id,
                    # An AI link never sets goal_id_manually_set — only a user choice is sticky.
                    goal_id=candidate.goal_id,
                    origin=_candidate_origin(origin, candidate.evidence, candidate.confidence),
                ),
                commit=False,
            )
    except Exception:
        logger.exception(f"Extraction pipeline failed for user {user_id} (source={source_type}).")
        await db.rollback()
        raise

    await db.commit()
    goal_links = sum(1 for candidate in result.tasks if candidate.goal_id is not None)
    logger.info(
        f"Extraction pipeline ran for user {user_id}: source={source_type}, saved {len(outcome.records)} memories, "
        f"tasks {len(resolved_tasks)}/{len(result.tasks)} promoted, "
        f"goals {goals_promoted}/{len(result.goals)} promoted, goal_links={goal_links}."
    )
    return outcome


async def _judge(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    texts: list[str],
    redactor: Redactor,
    outcome: ExtractionOutcome,
) -> list[tuple[str, uuid_pkg.UUID | None]]:
    """(action, id of the memory it replaces or retracts) per new memory. One call for the whole pass,
    made only when something similar is already stored; everything else is an `add`."""
    verdicts: list[tuple[str, uuid_pkg.UUID | None]] = [("add", None)] * len(texts)
    similar = [await search_similar_memories(db, user_id, text, replaceable_only=True) for text in texts]
    asked = [i for i, found in enumerate(similar) if found]
    if not asked:
        return verdicts
    outcome.judged = True
    judged = await judge_memories(user_id, [(texts[i], [r.summary for r in similar[i]]) for i in asked], redactor)
    for i, (action, index) in zip(asked, judged, strict=True):
        verdicts[i] = (action, similar[i][index].id if index is not None else None)
    return verdicts


async def _create_record(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    source_type: str,
    source_channel: str | None,
    *,
    summary: str,
    embed: bool,
    **blobs: Any,
) -> dict[str, Any]:
    record = await crud_memory_extraction_records.create(
        db=db,
        object=MemoryExtractionRecordCreate(
            user_id=user_id,
            source_type=source_type,  # type: ignore[arg-type]
            source_channel=source_channel,  # type: ignore[arg-type]
            summary=summary,
            prompt_version=EXTRACTION_PROMPT_VERSION,
            **blobs,
        ),
        schema_to_select=MemoryExtractionRecordRead,
        commit=False,
    )
    if embed:
        embedding_vector = await embed_text(summary)
        await crud_embeddings.create(
            db=db,
            object=EmbeddingCreate(memory_record_id=record["id"], embedding=embedding_vector),
            commit=False,
        )
    return record  # type: ignore[return-value]


def _candidate_origin(origin: ItemOrigin | None, evidence: str | None, confidence: float) -> dict[str, Any] | None:
    if origin is None:
        return None
    # model_validate, not model_copy: the excerpt cap is a validator.
    return ItemOrigin.model_validate({**origin.model_dump(), "excerpt": evidence, "confidence": confidence}).as_json()
