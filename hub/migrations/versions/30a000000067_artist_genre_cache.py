"""Add cached artist genre_sources and genres_checked_at columns."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "30a000000067"
down_revision = "30a000000066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("artists", sa.Column("genre_sources", JSONB, nullable=True))
    op.add_column("artists", sa.Column("genres_checked_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("artists", "genres_checked_at")
    op.drop_column("artists", "genre_sources")
