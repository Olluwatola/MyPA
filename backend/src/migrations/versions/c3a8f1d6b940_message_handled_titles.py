"""message.handled_titles (Feature 1.18)

Revision ID: c3a8f1d6b940
Revises: b7c4e9a1d235
Create Date: 2026-12-25

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3a8f1d6b940"
down_revision: str | None = "b7c4e9a1d235"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("message", sa.Column("handled_titles", postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column("message", "handled_titles")
