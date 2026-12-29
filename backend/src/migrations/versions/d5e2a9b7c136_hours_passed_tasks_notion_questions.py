"""awake and working hours, passed tasks, queued notion questions (1.20)

Revision ID: d5e2a9b7c136
Revises: c3a8f1d6b940
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d5e2a9b7c136"
down_revision: str | None = "c3a8f1d6b940"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

HOURS = {"awake_start": "07:00", "awake_end": "22:00", "work_start": "09:00", "work_end": "17:00"}


def upgrade() -> None:
    for name, default in HOURS.items():
        op.add_column("users", sa.Column(name, sa.Time(), server_default=sa.text(f"'{default}'"), nullable=False))
    op.add_column(
        "users",
        sa.Column(
            "work_days", postgresql.ARRAY(sa.SmallInteger()), server_default=sa.text("'{0,1,2,3,4}'"), nullable=False
        ),
    )
    op.add_column("tasks", sa.Column("closed_reason", sa.String(20), nullable=True))
    op.add_column("notion_block_sync", sa.Column("clarification_summary", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("notion_block_sync", "clarification_summary")
    op.drop_column("tasks", "closed_reason")
    for name in ("work_days", *HOURS):
        op.drop_column("users", name)
