"""Track the committed working copy separately from the original upload path.

Revision ID: e6906f78a2c4
Revises: b7c1d2e3f4a5
"""

from pathlib import Path

import sqlalchemy as sa

from alembic import op

revision = "e6906f78a2c4"
down_revision = "b7c1d2e3f4a5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("working_copy_path", sa.String(), nullable=True))


def downgrade() -> None:
    # Old versions of the app read the legacy path. Restore the currently
    # committed bytes there before removing the pointer.
    from app.services.file_service import get_original_path, restore_snapshot

    connection = op.get_bind()
    projects = connection.execute(
        sa.text("SELECT file_path, working_copy_path FROM projects WHERE working_copy_path IS NOT NULL")
    )
    for legacy_path, working_path in projects:
        destination = Path(legacy_path).resolve()
        if destination == get_original_path(legacy_path).resolve():
            raise ValueError("Cannot downgrade a project whose legacy working path resolves to its original upload")
        restore_snapshot(working_path, legacy_path)
    op.drop_column("projects", "working_copy_path")
