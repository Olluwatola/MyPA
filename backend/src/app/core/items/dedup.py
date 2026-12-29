"""Near-duplicate skip for tasks and goals auto-created by `run_memory_extraction_pipeline`
(decisions-log.md 2026-09-24), and for onboarding goal suggestions (core/goals/onboarding.py).
Notion is not covered: it already blocks re-creation through its kept `notion_block_link`
rows, with no time limit.

One engine for both types, driven by a small `DedupSpec` (which model, which fields may be
filled, which statuses count as live/closed, which config values). Titles are embedded on
the fly with the local model to shortlist look-alikes (core/llm/duplicate_judge.py decides), never
stored — that keeps the 2026-09-06 embeddings-scope
decision (only summaries get stored embeddings) intact. Cost stays low because this only
runs when an extraction yields at least one confident candidate, embeds everything in one
batch call, and compares against a bounded list.
"""

import re
import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_ai_access_audits import crud_ai_access_audits
from ...crud.crud_ai_decision_logs import crud_ai_decision_logs
from ...crud.crud_goals import crud_goals
from ...crud.crud_tasks import crud_tasks
from ...models.goal import Goal
from ...models.task import Task
from ...schemas.ai_access_audit import AiAccessAuditCreateInternal
from ...schemas.ai_decision_log import AiDecisionLogCreateInternal
from ...schemas.memory_extraction_record import ExtractedGoal, ExtractedTaskCandidate
from ..config import settings
from ..llm.duplicate_judge import judge_duplicates
from ..llm.embedding_model import embed_texts
from ..llm.similarity import cosine_similarity
from ..logger import logging
from .sticky import GOAL_STICKY_FLAGS, TASK_STICKY_FLAGS

logger = logging.getLogger(__name__)

CandidateT = TypeVar("CandidateT", ExtractedTaskCandidate, ExtractedGoal)


@dataclass(frozen=True)
class DedupSpec:
    model: type[Task] | type[Goal]
    crud: Any
    # Fields a near-duplicate may fill on an existing OPEN item — only when empty there
    # and not sticky. Never `title` (a match already means "the same item").
    fillable_fields: tuple[str, ...]
    sticky_flags: dict[str, str]
    # Always in the pool, however old.
    live_statuses: tuple[str, ...]
    # In the pool only if updated within `lookback_days` ("done within N days" uses
    # `updated_at` as a stand-in: there is no `completed_at` column).
    closed_statuses: tuple[str, ...]
    similarity_threshold: float
    lookback_days: int
    max_existing: int
    label: str


def task_dedup_spec() -> DedupSpec:
    """Never `urgency` among the fillable fields: it always has a value ("medium" by
    default on both tasks and extracted candidates), so it's never blank. `goal_id` is
    fillable: a confident AI link can fill an unlinked open task, unless the user set or
    cleared its link by hand."""
    return DedupSpec(
        model=Task,
        crud=crud_tasks,
        fillable_fields=("due_date", "description", "effort_level", "goal_id"),
        sticky_flags=TASK_STICKY_FLAGS,
        live_statuses=("open",),
        closed_statuses=("done",),
        similarity_threshold=settings.TASK_DEDUP_SIMILARITY_THRESHOLD,
        lookback_days=settings.TASK_DEDUP_LOOKBACK_DAYS,
        max_existing=settings.TASK_DEDUP_MAX_EXISTING_TASKS,
        label="task",
    )


def goal_dedup_spec() -> DedupSpec:
    """A paused goal is still a goal the user has, so it's always in the pool (skipped on a
    match, but never filled — only open matches are filled). A dropped goal is treated like
    a done one: in the pool for the lookback window (decisions-log.md 2026-09-24)."""
    return DedupSpec(
        model=Goal,
        crud=crud_goals,
        fillable_fields=("description", "horizon", "target_date"),
        sticky_flags=GOAL_STICKY_FLAGS,
        live_statuses=("open", "paused"),
        closed_statuses=("done", "dropped"),
        similarity_threshold=settings.GOAL_DEDUP_SIMILARITY_THRESHOLD,
        lookback_days=settings.GOAL_DEDUP_LOOKBACK_DAYS,
        max_existing=settings.GOAL_DEDUP_MAX_EXISTING_GOALS,
        label="goal",
    )


async def load_dedup_pool(db: AsyncSession, spec: DedupSpec, user_id: uuid_pkg.UUID) -> list[dict[str, Any]]:
    """The user's live items, plus closed/deleted ones from the last `lookback_days`.
    Plain SQLAlchemy, not FastCRUD — the OR spans several columns, which FastCRUD's
    per-column `__or` can't express. The one read of these tables that includes deleted
    rows on purpose."""
    model = spec.model
    cutoff = datetime.now(UTC) - timedelta(days=spec.lookback_days)
    flag_columns = [spec.sticky_flags[field] for field in spec.fillable_fields if field in spec.sticky_flags]
    names = dict.fromkeys(("id", "title", "status", "is_deleted", *spec.fillable_fields, *flag_columns))
    if model is Task:
        names["due_date"] = None
    columns = [getattr(model, name) for name in names]
    stmt = (
        select(*columns)
        .where(
            model.user_id == user_id,
            or_(
                and_(model.is_deleted.is_(False), model.status.in_(spec.live_statuses)),
                and_(model.is_deleted.is_(False), model.status.in_(spec.closed_statuses), model.updated_at >= cutoff),
                and_(model.is_deleted.is_(True), model.deleted_at >= cutoff),
            ),
        )
        .order_by(model.created_at.desc())
        .limit(spec.max_existing)
    )
    result = await db.execute(stmt)
    pool = [dict(row) for row in result.mappings().all()]
    if len(pool) >= spec.max_existing:
        logger.warning(
            f"{spec.label.capitalize()} dedup pool for user {user_id} hit the {spec.max_existing}-item cap; "
            f"older {spec.label}s were not compared."
        )
    return pool


def _blank_fields(spec: DedupSpec, target: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    """Fields empty on `target` (and not sticky there) that `source` has a value for."""
    blanks = {}
    for field in spec.fillable_fields:
        flag = spec.sticky_flags.get(field)
        if flag and target.get(flag):
            continue
        if not target.get(field) and source.get(field):
            blanks[field] = source[field]
    return blanks


SHORTLIST_PER_ITEM = 3  # how many look-alikes of one new item the judge is shown

_MARKERS = re.compile(
    r"\d+|\bq[1-4]\b|\b(?:january|february|march|april|june|july|august|september|october|november|december"
    r"|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b"
)


def _title_key(title: str) -> str:
    return " ".join(title.lower().split())


def _markers(title: str) -> set[str]:
    """Numbers, quarters, months and weekdays: two titles that differ in these are different items."""
    return set(_MARKERS.findall(title.lower()))


def _comes_round_again(new: dict[str, Any], old: dict[str, Any]) -> bool:
    """A later due date on something already done or deleted is a new round of it."""
    closed = old.get("is_deleted") or old.get("status") in ("done", "dropped")
    new_due, old_due = new.get("due_date"), old.get("due_date")
    return bool(closed and new_due and old_due and str(new_due) > str(old_due))


def _describe(item: dict[str, Any]) -> str:
    state = "deleted" if item.get("is_deleted") else item.get("status")
    due = f", due {item['due_date']}" if item.get("due_date") else ""
    return f"{item['title']} [{state or 'new'}{due}]"


async def find_duplicates(
    user_id: uuid_pkg.UUID,
    spec: DedupSpec,
    new: list[dict[str, Any]],
    existing: list[dict[str, Any]],
    *,
    within_new: bool = True,
) -> tuple[list[int | None], list[dict[str, Any] | None], list[dict[str, Any]]]:
    """For each new item: the earlier new item it repeats (or None), the existing item it repeats (or
    None), and the existing items the judge was shown. The same title is the same item, different
    numbers or dates never are, and everything in between goes to one model call."""
    if not new:
        return [], [], []
    vectors = await embed_texts([item["title"] for item in [*new, *existing]])
    everything = [*new, *existing]

    same: dict[int, list[tuple[float, int]]] = {}  # new index -> (score, index into `everything`)
    asked: list[tuple[int, int, float]] = []
    for i, item in enumerate(new):
        others = [*(range(i) if within_new else []), *range(len(new), len(everything))]
        close: list[tuple[float, int]] = []
        for j in others:
            other = everything[j]
            if _comes_round_again(item, other):
                continue
            if _title_key(item["title"]) == _title_key(other["title"]):
                same.setdefault(i, []).append((2.0, j))
                continue
            score = cosine_similarity(vectors[i], vectors[j])
            if score >= spec.similarity_threshold and _markers(item["title"]) == _markers(other["title"]):
                close.append((score, j))
        if i not in same:
            asked += [(i, j, score) for score, j in sorted(close, reverse=True)[:SHORTLIST_PER_ITEM]]

    verdicts = await judge_duplicates(user_id, [(_describe(new[i]), _describe(everything[j])) for i, j, _ in asked])
    for index, (i, j, score) in enumerate(asked):
        if index in verdicts:
            same.setdefault(i, []).append((score, j))

    repeats: list[int | None] = []
    matches: list[dict[str, Any] | None] = []
    for i in range(len(new)):
        found = sorted(same.get(i, []), reverse=True)
        matches.append(next((everything[j] for _, j in found if j >= len(new)), None))
        repeats.append(next((j for _, j in found if j < len(new)), None))
    shown = {j: everything[j] for _, j, _ in asked if j >= len(new)}
    return repeats, matches, list(shown.values())


async def record_judged(db: AsyncSession, spec: DedupSpec, user_id: uuid_pkg.UUID, shown: list[dict[str, Any]]) -> None:
    """One access-audit row per existing item the judge was shown. Joins the caller's transaction."""
    for item in shown:
        await crud_ai_access_audits.create(
            db=db,
            object=AiAccessAuditCreateInternal(
                user_id=user_id, actor="duplicate_judge", source_type=spec.label, source_id=item["id"],
                purpose="duplicate check",
            ),
            commit=False,
        )


async def fill_blanks(db: AsyncSession, spec: DedupSpec, existing: dict[str, Any], candidate: dict[str, Any]) -> None:
    """Copies only empty, non-sticky `fillable_fields` from `candidate` onto the existing
    open item — never overwrites a filled field. Runs inside the caller's transaction
    (`commit=False`). Updates `existing` in place so a second candidate matching the same
    item in this run sees the fresh values."""
    fields = _blank_fields(spec, existing, candidate)
    if not fields:
        return
    await spec.crud.update(db=db, object=fields, id=existing["id"], commit=False)
    existing.update(fields)


def is_open_match(item: dict[str, Any]) -> bool:
    """Only an open, non-deleted match gets its blanks filled; any other match is just skipped."""
    return item["status"] == "open" and not item["is_deleted"]


async def resolve_candidates(
    db: AsyncSession, spec: DedupSpec, user_id: uuid_pkg.UUID, candidates: list[CandidateT]
) -> list[CandidateT]:
    """Returns only the candidates that should become NEW rows. A duplicate of an open item fills that
    item's blanks; a duplicate of any other pooled item (paused goal, recently done/dropped/deleted) is
    skipped. Duplicates within the batch merge, highest confidence winning."""
    if not candidates:
        return []

    pool = await load_dedup_pool(db, spec, user_id)
    ordered = sorted(candidates, key=lambda c: c.confidence, reverse=True)
    repeats, matches, shown = await find_duplicates(user_id, spec, [c.model_dump() for c in ordered], pool)
    await record_judged(db, spec, user_id, shown)

    kept: dict[int, CandidateT] = {}
    merged = skipped = 0
    for i, candidate in enumerate(ordered):
        existing, first = matches[i], repeats[i]
        if existing is not None:
            if is_open_match(existing):
                await fill_blanks(db, spec, existing, candidate.model_dump())
            skipped += 1
        elif first is not None and first in kept:
            blanks = _blank_fields(spec, kept[first].model_dump(), candidate.model_dump())
            kept[first] = kept[first].model_copy(update=blanks)
            merged += 1
        else:
            kept[i] = candidate
    if merged or skipped:
        await crud_ai_decision_logs.create(
            db=db,
            object=AiDecisionLogCreateInternal(
                user_id=user_id, conversation_id=None, prompt_version="duplicates@1", steps=0, verified=False,
                tools=[{"engine": "duplicate_check", "type": spec.label, "skipped": skipped, "merged": merged}],
            ),
            commit=False,
        )
    return list(kept.values())
