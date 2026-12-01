"""add horizon_reason to goals (1.10.13 — goal-horizon-guess engine #10)

Revision ID: d1a9f3e07c42
Revises: c4e7b2f8a019
Create Date: 2026-12-01 00:00:00.000000

Hand-written, matching every other migration in this repo. One nullable text column holding the
one-line grounded reason the horizon guess (LLM or the target_date short-circuit) produced, so the
UI can surface it on hover/detail. Nullable, no server default: rows written before 1.10.13 simply
have no reason.

Branched off the consolidation tip alongside 1.10.12 → two alembic heads, reconciled at merge (the
same pattern the 1.10.9/1.10.10/1.10.11 batch handled).
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d1a9f3e07c42"
down_revision: Union[str, None] = "a7c1e3f09b24"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("goals", sa.Column("horizon_reason", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("goals", "horizon_reason")
