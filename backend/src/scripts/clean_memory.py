"""Delete the junk memories saved before extraction@3 (1.16): chat and email rows with no task, goal or
preference that no task or goal points to. Calendar and Notion rows are left alone.

Two steps, so you decide what goes. PERMANENT — take a database dump first, and run it only once the
new extraction is live.

    uv run python -m src.scripts.clean_memory            # dry run: writes memory_cleanup.txt
    (delete from that file the lines you want to KEEP)
    uv run python -m src.scripts.clean_memory --delete   # deletes the ids still in the file

The file holds memory summaries; delete it when you are done.
"""

import argparse
import asyncio
import uuid as uuid_pkg
from pathlib import Path

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..app.core.db.database import local_session
from ..app.core.llm.extraction import EXTRACTION_PROMPT_VERSION
from ..app.models.goal import Goal
from ..app.models.memory_extraction_record import MemoryExtractionRecord as Record
from ..app.models.task import Task

LIST_PATH = Path("memory_cleanup.txt")


def junk_query():  # type: ignore[no-untyped-def]
    return (
        select(Record.id, Record.source_type, Record.created_at, Record.summary)
        .where(
            Record.source_type.in_(("conversation", "email")),
            or_(Record.prompt_version.is_(None), Record.prompt_version != EXTRACTION_PROMPT_VERSION),
            func.jsonb_array_length(Record.tasks) == 0,
            func.jsonb_array_length(Record.goals) == 0,
            func.jsonb_array_length(Record.preferences) == 0,
            ~select(Task.id).where(Task.memory_record_id == Record.id).exists(),
            ~select(Goal.id).where(Goal.memory_record_id == Record.id).exists(),
        )
        # "conversation" sorts before "email": chat first, email listed separately.
        .order_by(Record.source_type, Record.created_at)
    )


def ids_in(text: str) -> list[uuid_pkg.UUID]:
    """The ids on the lines the user left in the list."""
    return [uuid_pkg.UUID(line.split("\t")[0]) for line in text.splitlines() if line and not line.startswith("#")]


async def write_list(db: AsyncSession) -> None:
    rows = (await db.execute(junk_query())).all()
    lines, source = [], None
    for row in rows:
        if row.source_type != source:
            source = row.source_type
            lines.append(f"# --- {source} ---")
        lines.append(f"{row.id}\t{row.created_at:%Y-%m-%d}\t{' '.join(row.summary.split())}")
    LIST_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(rows)} candidates written to {LIST_PATH.resolve()}. Nothing deleted.")


async def delete_listed(db: AsyncSession) -> None:
    listed = set(ids_in(LIST_PATH.read_text(encoding="utf-8")))
    # Re-checked, so a row that has gained a task or goal since the dry run survives.
    ids = [row.id for row in (await db.execute(junk_query())).all() if row.id in listed]
    await db.execute(delete(Record).where(Record.id.in_(ids)))  # embeddings cascade
    await db.commit()
    print(f"Deleted {len(ids)} of {len(listed)} listed memories.")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--delete", action="store_true", help=f"delete the ids listed in {LIST_PATH}")
    args = parser.parse_args()
    async with local_session() as db:
        await (delete_listed(db) if args.delete else write_list(db))


if __name__ == "__main__":
    asyncio.run(main())
