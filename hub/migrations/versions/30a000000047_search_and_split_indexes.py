"""Stored folded search keys with pg_trgm GIN indexes and indexed album split keys.

Removes full-table Python scans from song_search.found, albums.found, album_splits.split_groups,
artists.find and artists.suggestions.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.matching.search_keys import album_search_folded, album_split_key, fold_text, track_search_folded

revision = "30a000000047"
down_revision = "30a000000046"
branch_labels = None
depends_on = None

BATCH = 2000


def _backfill_tracks(bind: sa.Connection) -> None:
    tracks = sa.table(
        "tracks",
        sa.column("id", sa.Integer),
        sa.column("artist", sa.String),
        sa.column("title", sa.String),
        sa.column("album", sa.String),
        sa.column("catalog", sa.JSON),
        sa.column("search_folded", sa.Text),
    )
    last_id = 0
    while True:
        rows = bind.execute(
            sa.select(tracks.c.id, tracks.c.artist, tracks.c.title, tracks.c.album, tracks.c.catalog)
            .where(tracks.c.id > last_id)
            .order_by(tracks.c.id)
            .limit(BATCH)
        ).all()
        if not rows:
            break
        params = [
            {"tid": tid, "val": track_search_folded(artist, title, album, catalog)}
            for tid, artist, title, album, catalog in rows
        ]
        bind.execute(
            tracks.update().where(tracks.c.id == sa.bindparam("tid")).values(search_folded=sa.bindparam("val")),
            params,
        )
        last_id = rows[-1][0]


def _backfill_albums(bind: sa.Connection) -> None:
    albums = sa.table(
        "albums",
        sa.column("id", sa.Integer),
        sa.column("album_artist", sa.String),
        sa.column("title", sa.String),
        sa.column("search_folded", sa.Text),
        sa.column("split_key", sa.Text),
    )
    last_id = 0
    while True:
        rows = bind.execute(
            sa.select(albums.c.id, albums.c.album_artist, albums.c.title)
            .where(albums.c.id > last_id)
            .order_by(albums.c.id)
            .limit(BATCH)
        ).all()
        if not rows:
            break
        params = [
            {"aid": aid, "folded": album_search_folded(artist, title), "skey": album_split_key(title, artist)}
            for aid, artist, title in rows
        ]
        bind.execute(
            albums.update()
            .where(albums.c.id == sa.bindparam("aid"))
            .values(search_folded=sa.bindparam("folded"), split_key=sa.bindparam("skey")),
            params,
        )
        last_id = rows[-1][0]


def _backfill_names(bind: sa.Connection, table_name: str) -> None:
    tbl = sa.table(table_name, sa.column("id", sa.Integer), sa.column("name", sa.String), sa.column("folded", sa.Text))
    last_id = 0
    while True:
        rows = bind.execute(
            sa.select(tbl.c.id, tbl.c.name).where(tbl.c.id > last_id).order_by(tbl.c.id).limit(BATCH)
        ).all()
        if not rows:
            break
        params = [{"rid": rid, "val": fold_text(name)} for rid, name in rows]
        bind.execute(
            tbl.update().where(tbl.c.id == sa.bindparam("rid")).values(folded=sa.bindparam("val")),
            params,
        )
        last_id = rows[-1][0]


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.add_column("tracks", sa.Column("search_folded", sa.Text(), nullable=False, server_default=""))
    op.add_column("albums", sa.Column("search_folded", sa.Text(), nullable=False, server_default=""))
    op.add_column("albums", sa.Column("split_key", sa.Text(), nullable=True))
    op.add_column("track_names", sa.Column("folded", sa.Text(), nullable=False, server_default=""))
    op.add_column("album_names", sa.Column("folded", sa.Text(), nullable=False, server_default=""))
    op.add_column("artists", sa.Column("folded", sa.Text(), nullable=False, server_default=""))
    op.add_column("artist_names", sa.Column("folded", sa.Text(), nullable=False, server_default=""))

    bind = op.get_bind()
    _backfill_tracks(bind)
    _backfill_albums(bind)
    for name in ("track_names", "album_names", "artists", "artist_names"):
        _backfill_names(bind, name)

    op.execute("CREATE INDEX ix_tracks_search_folded_trgm ON tracks USING gin (search_folded gin_trgm_ops)")
    op.execute("CREATE INDEX ix_albums_search_folded_trgm ON albums USING gin (search_folded gin_trgm_ops)")
    op.create_index("ix_albums_split_key", "albums", ["split_key"])
    op.execute("CREATE INDEX ix_track_names_folded_trgm ON track_names USING gin (folded gin_trgm_ops)")
    op.execute("CREATE INDEX ix_album_names_folded_trgm ON album_names USING gin (folded gin_trgm_ops)")
    op.execute("CREATE INDEX ix_artists_folded_trgm ON artists USING gin (folded gin_trgm_ops)")
    op.execute("CREATE INDEX ix_artist_names_folded_trgm ON artist_names USING gin (folded gin_trgm_ops)")
    op.create_index("ix_artists_folded", "artists", ["folded"])
    op.create_index("ix_artist_names_folded", "artist_names", ["folded"])


def downgrade() -> None:
    op.drop_index("ix_artist_names_folded", table_name="artist_names")
    op.drop_index("ix_artists_folded", table_name="artists")
    op.drop_index("ix_artist_names_folded_trgm", table_name="artist_names")
    op.drop_index("ix_artists_folded_trgm", table_name="artists")
    op.drop_index("ix_album_names_folded_trgm", table_name="album_names")
    op.drop_index("ix_track_names_folded_trgm", table_name="track_names")
    op.drop_index("ix_albums_split_key", table_name="albums")
    op.drop_index("ix_albums_search_folded_trgm", table_name="albums")
    op.drop_index("ix_tracks_search_folded_trgm", table_name="tracks")

    op.drop_column("artist_names", "folded")
    op.drop_column("artists", "folded")
    op.drop_column("album_names", "folded")
    op.drop_column("track_names", "folded")
    op.drop_column("albums", "split_key")
    op.drop_column("albums", "search_folded")
    op.drop_column("tracks", "search_folded")
