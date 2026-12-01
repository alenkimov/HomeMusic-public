"""Keep recording links from attached singles and EPs."""

import sqlalchemy as sa
from alembic import op

revision = "30a000000038"
down_revision = "30a000000037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_release_track_links",
        sa.Column("release_id", sa.Integer(), sa.ForeignKey("catalog_releases.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("track_ref", sa.String(64), primary_key=True),
        sa.Column("album_track_ref", sa.String(64), nullable=False),
        sa.Column("relation", sa.String(8), nullable=False),
        sa.Column("label", sa.String(64)),
        sa.CheckConstraint("(relation = 'same' AND label IS NULL) OR (relation = 'version' AND label IS NOT NULL)",
                           name="ck_catalog_release_track_relation"),
    )
    op.create_index("ix_catalog_release_track_links_track_ref", "catalog_release_track_links", ["track_ref"])
    op.create_index("ix_catalog_release_track_original", "catalog_release_track_links", ["album_track_ref", "relation"])


def downgrade() -> None:
    op.drop_table("catalog_release_track_links")
