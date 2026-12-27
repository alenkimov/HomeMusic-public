"""Reset stale genre check timestamps for artists and their tracks so expanded micro-genres backfill."""

from __future__ import annotations

from alembic import op

revision = "30a000000074"
down_revision = "30a000000073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            """
            UPDATE tracks
            SET genres_checked_at = NULL
            WHERE genres_checked_at IS NOT NULL
              AND (
                  genre_sources IS NULL
                  OR (
                      NOT (genre_sources::jsonb ? 'musicbrainz')
                      AND NOT (genre_sources::jsonb ? 'spotify')
                  )
                  OR id IN (
                      SELECT ta.track_id
                      FROM track_artists ta
                      JOIN artists a ON a.id = ta.artist_id
                      WHERE ta.position = 0 AND a.genres_checked_at IS NOT NULL
                  )
              )
            """
        )
        op.execute(
            """
            UPDATE artists
            SET genres_checked_at = NULL
            WHERE genres_checked_at IS NOT NULL
            """
        )


def downgrade() -> None:
    pass
