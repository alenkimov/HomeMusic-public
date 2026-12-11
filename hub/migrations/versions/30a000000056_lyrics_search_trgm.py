"""Normalize `ё → е` in `lyrics.search_text` and add a GIN pg_trgm index for fast lyrics search."""

from __future__ import annotations

from alembic import op

revision = "30a000000056"
down_revision = "30a000000055"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE lyrics SET search_text = replace(search_text, 'ё', 'е') WHERE search_text LIKE '%ё%'")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_lyrics_search_text_trgm "
        "ON lyrics USING gin (search_text gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_lyrics_search_text_trgm")
