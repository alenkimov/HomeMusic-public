"""The library's names cleaned once more, with what `titles.clean` reads now: a credit behind a semicolon in a
bracket («(Remix; feat. X)»), in a bracket a catalog left unclosed, a name that came garbled («ÐÐ½Ð¾Ð²Ñ»), a file's
name («….mp3»), and the albums' names too («Superlove (feat. Oh Wonder)» of a single) — each name it had kept as one
of its names (`titles_clean`, queued here). And «Shinkaisyouzyo -deep sea girl- (feat. …)», whose dash the download
cut with the credit, gets it back (`tracks_retag` writes its file).

Revision ID: 30a000000029
Revises: 30a000000028
"""
from typing import Sequence, Union

from alembic import op

revision: str = '30a000000029'
down_revision: Union[str, None] = '30a000000028'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None



def upgrade() -> None:
    op.execute("""
        WITH fixed AS (
            UPDATE tracks SET title = title || '-'
            WHERE renamed_at IS NULL AND catalog ->> 'title' LIKE title || '- (%'
            RETURNING id
        )
        INSERT INTO jobs (kind, payload_json, status, priority, attempts, max_attempts, run_after, created_at, updated_at)
        SELECT 'tracks_retag', jsonb_build_object('track_ids', jsonb_agg(id)), 'queued', 0, 0, 3, now(), now(), now()
        FROM fixed HAVING count(*) > 0
    """)
    op.execute("""
        INSERT INTO jobs (kind, payload_json, status, priority, attempts, max_attempts, run_after, created_at, updated_at)
        SELECT 'titles_clean', '{"user_id": null}'::jsonb, 'queued', 0, 0, 3, now(), now(), now()
        WHERE EXISTS (SELECT 1 FROM tracks) OR EXISTS (SELECT 1 FROM albums)
    """)


def downgrade() -> None:
    pass  # the names they had are kept as their names
