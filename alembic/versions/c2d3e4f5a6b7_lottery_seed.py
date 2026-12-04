"""Verifiable lottery: a secret seed per session, its hash shown before the draw.

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c2d3e4f5a6b7"
down_revision: str | Sequence[str] | None = "b1c2d3e4f5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing sessions keep NULL: their lottery stays a plain random draw without a proof.
    op.add_column("queue_sessions", sa.Column("lottery_seed", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("queue_sessions", "lottery_seed")
