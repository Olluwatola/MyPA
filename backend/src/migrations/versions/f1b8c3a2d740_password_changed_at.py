"""when the password last changed, to end older sessions (1.22)

Revision ID: f1b8c3a2d740
Revises: e7a4c1d95b20
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1b8c3a2d740"
down_revision: str | None = "e7a4c1d95b20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "password_changed_at")
