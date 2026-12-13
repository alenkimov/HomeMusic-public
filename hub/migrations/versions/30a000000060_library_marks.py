"""Store per-account album pins and playlist likes and pins."""

import sqlalchemy as sa
from alembic import op

revision = "30a000000060"
down_revision = "30a000000059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "library_marks",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("path", sa.String(512), primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("playlist_id", sa.Integer(), sa.ForeignKey("playlists.id", ondelete="CASCADE"), index=True),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("artist", sa.String(512), nullable=False),
        sa.Column("cover", sa.String(4096)),
        sa.Column("liked", sa.Boolean(), nullable=False),
        sa.Column("pinned_at", sa.DateTime()),
    )


def downgrade() -> None:
    op.drop_table("library_marks")
