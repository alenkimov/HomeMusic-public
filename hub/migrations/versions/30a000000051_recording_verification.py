"""Add columns for grey-track autofill scheduling and library preview-audio audit."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000051"
down_revision = "30a000000050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tracks", sa.Column("grey_checked_at", sa.DateTime, nullable=True))
    op.add_column("track_files", sa.Column("preview_checked_at", sa.DateTime, nullable=True))
    op.add_column("track_files", sa.Column("preview_likeness", sa.Float, nullable=True))


def downgrade() -> None:
    op.drop_column("track_files", "preview_likeness")
    op.drop_column("track_files", "preview_checked_at")
    op.drop_column("tracks", "grey_checked_at")
