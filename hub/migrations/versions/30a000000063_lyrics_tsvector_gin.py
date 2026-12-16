"""Add partial GIN tsvector index (`simple`, `ё -> е`) on `lyrics.search_text` for fast fuzzy lyric search."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000063"
down_revision = "30a000000062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_lyrics_search_text_tsv",
        "lyrics",
        [sa.text("to_tsvector('simple'::regconfig, replace(lower(search_text), 'ё', 'е'))")],
        postgresql_using="gin",
        postgresql_where=sa.text("kind <> 'none' AND search_text IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_lyrics_search_text_tsv", table_name="lyrics")
