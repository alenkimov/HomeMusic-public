"""The names of tracks a download cut a dash of at an edge get it back.

`titles.clean` stripped every dash at the edges of a name, a name's own too: «Reunion -Hello ver.-» came in as
«Reunion -Hello ver.», «-閑話-» as «閑話». It strips only what a cut of a credit leaves dangling now; the tracks
brought in before get the catalog's name back — where it differs from theirs by those dashes alone and nobody renamed
the track by hand — and their files are written again (`tracks_retag`).

Revision ID: 30a000000028
Revises: 30a000000027
"""
from typing import Sequence, Union

from alembic import op

revision: str = '30a000000028'
down_revision: Union[str, None] = '30a000000027'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        WITH fixed AS (
            UPDATE tracks SET title = catalog ->> 'title'
            WHERE renamed_at IS NULL AND catalog ->> 'title' IS NOT NULL AND catalog ->> 'title' <> title
              AND btrim(catalog ->> 'title', ' -–—') = title
            RETURNING id
        )
        INSERT INTO jobs (kind, payload_json, status, priority, attempts, max_attempts, run_after, created_at, updated_at)
        SELECT 'tracks_retag', jsonb_build_object('track_ids', jsonb_agg(id)), 'queued', 0, 0, 3, now(), now(), now()
        FROM fixed HAVING count(*) > 0
    """)


def downgrade() -> None:
    pass  # the names are the catalog's: nothing to go back to
