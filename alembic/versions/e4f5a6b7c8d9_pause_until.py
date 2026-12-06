"""A pause with an end: not_ready ends by itself at not_ready_until.

Revision ID: e4f5a6b7c8d9
Revises: d3e4f5a6b7c8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4f5a6b7c8d9"
down_revision: str | Sequence[str] | None = "d3e4f5a6b7c8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "entries", sa.Column("not_ready_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        "ix_entries_not_ready_until",
        "entries",
        ["not_ready_until"],
        postgresql_where=sa.text("not_ready_until IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_entries_not_ready_until", table_name="entries")
    op.drop_column("entries", "not_ready_until")
