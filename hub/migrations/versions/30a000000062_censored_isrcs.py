"""Add censored ISRC tracking (track_isrcs.censored, catalog_clean_isrcs) and catalog_releases.is_clean_edition."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000062"
down_revision = "30a000000061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("track_isrcs", sa.Column("censored", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("catalog_releases", sa.Column("is_clean_edition", sa.Boolean(), nullable=False, server_default="false"))
    op.create_table(
        "catalog_clean_isrcs",
        sa.Column("isrc", sa.String(16), primary_key=True),
        sa.Column("explicit_isrc", sa.String(16), nullable=True),
        sa.Column("release_id", sa.Integer(), sa.ForeignKey("catalog_releases.id", ondelete="SET NULL"), nullable=True),
        sa.Column("clean_ref", sa.String(128), nullable=True),
        sa.Column("explicit_ref", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_catalog_clean_isrcs_explicit_isrc", "catalog_clean_isrcs", ["explicit_isrc"])
    op.create_index("ix_catalog_clean_isrcs_release_id", "catalog_clean_isrcs", ["release_id"])


def downgrade() -> None:
    op.drop_index("ix_catalog_clean_isrcs_release_id", table_name="catalog_clean_isrcs")
    op.drop_index("ix_catalog_clean_isrcs_explicit_isrc", table_name="catalog_clean_isrcs")
    op.drop_table("catalog_clean_isrcs")
    op.drop_column("catalog_releases", "is_clean_edition")
    op.drop_column("track_isrcs", "censored")
