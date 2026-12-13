"""Keep the existing order once. New lists sort after explicit positions."""

import sqlalchemy as sa
from alembic import op

revision = "30a000000059"
down_revision = "30a000000058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("playlists", sa.Column("position", sa.Integer(), nullable=True))
    op.execute("""
        WITH ranked AS (
            SELECT id, row_number() OVER (PARTITION BY user_id ORDER BY updated_at DESC, id DESC) AS rank
            FROM playlists WHERE kind = 'user'
        )
        UPDATE playlists SET position = ranked.rank FROM ranked WHERE playlists.id = ranked.id
    """)


def downgrade() -> None:
    op.drop_column("playlists", "position")
