"""Add optional wide header banner columns to playlists."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000072"
down_revision = "30a000000071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("playlists", sa.Column("banner_image", sa.LargeBinary(), nullable=True))
    op.add_column("playlists", sa.Column("banner_key", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("playlists", "banner_key")
    op.drop_column("playlists", "banner_image")
