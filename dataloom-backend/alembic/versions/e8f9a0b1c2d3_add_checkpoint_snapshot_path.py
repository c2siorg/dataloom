"""add a snapshot file to checkpoints

Revision ID: e8f9a0b1c2d3
Revises: b7c1d2e3f4a5
Create Date: 2026-12-07 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e8f9a0b1c2d3"
down_revision: str | Sequence[str] | None = "b7c1d2e3f4a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Record a byte copy of the working copy on each checkpoint.

    Existing checkpoints get NULL and keep restoring by replaying the change
    log. They are not backfilled from a replay: a replay is exactly what can
    differ from the data that was saved, so storing its result would make the
    difference permanent.
    """
    op.add_column("checkpoints", sa.Column("snapshot_path", sa.String(), nullable=True))


def downgrade() -> None:
    """Drop the column. The snapshot files stay on disk until the project is deleted."""
    op.drop_column("checkpoints", "snapshot_path")
