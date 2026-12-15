"""Add real-time tidy pipeline indexes, incremental dirty flags, lyric MinHash table, and AI batch queue."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.matching.normalize import normalize_title

revision = "30a000000061"
down_revision = "30a000000060"
branch_labels = None
depends_on = None


def _backfill_track_song_keys(conn: sa.Connection) -> None:
    rows = conn.execute(sa.text("SELECT id, title FROM tracks WHERE title IS NOT NULL")).all()
    if not rows:
        return
    stmt = sa.text(
        "UPDATE tracks AS t SET song_key = v.sk "
        "FROM (SELECT unnest(CAST(:ids AS integer[])) AS id, unnest(CAST(:sks AS text[])) AS sk) AS v "
        "WHERE t.id = v.id"
    )
    chunk = 2000
    for start in range(0, len(rows), chunk):
        part = rows[start : start + chunk]
        ids = [int(r[0]) for r in part]
        sks = [normalize_title(str(r[1])).latin[:256] for r in part]
        conn.execute(stmt, {"ids": ids, "sks": sks})


def _backfill_catalog_release_refs(conn: sa.Connection) -> None:
    # 1. Fast pure-SQL backfill for `has_tracks` and valid `release_day`.
    conn.execute(sa.text(
        "UPDATE catalog_release_refs SET "
        "has_tracks = ("
        "  jsonb_typeof(album_json->'tracks') = 'array'"
        "  AND jsonb_array_length(album_json->'tracks') > 0"
        "  AND (album_json->'nb_tracks' IS NULL OR jsonb_typeof(album_json->'nb_tracks') = 'null'"
        "       OR jsonb_array_length(album_json->'tracks') = (album_json->>'nb_tracks')::int)"
        "), "
        "release_day = CASE "
        "  WHEN length(left(COALESCE(album_json->>'release_date', ''), 10)) = 10 "
        "       AND right(left(album_json->>'release_date', 10), 6) <> '-01-01' "
        "  THEN left(album_json->>'release_date', 10) "
        "  ELSE NULL "
        "END "
        "WHERE album_json IS NOT NULL"
    ))
    # 2. Compute canonical `title_key` and `is_solo` for rows with non-empty solo-eligible dates.
    #    We also backfill `title_key` for all solo-dated rows (the exact rows queried by `ix_catalog_release_refs_solo_key`).
    rows = conn.execute(sa.text(
        "SELECT ref, album_json->>'title' AS title, "
        "  (release_day IS NOT NULL AND ("
        "    album_json->'artists' IS NULL OR jsonb_typeof(album_json->'artists') <> 'array' "
        "    OR jsonb_array_length(album_json->'artists') <= 1"
        "  )) AS solo_cand "
        "FROM catalog_release_refs "
        "WHERE album_json IS NOT NULL AND album_json->>'title' IS NOT NULL AND release_day IS NOT NULL"
    )).all()
    if not rows:
        return
    stmt = sa.text(
        "UPDATE catalog_release_refs AS c "
        "SET title_key = NULLIF(v.tk, ''), is_solo = (v.tk <> '' AND v.sc) "
        "FROM (SELECT unnest(CAST(:refs AS text[])) AS ref, "
        "             unnest(CAST(:tks AS text[])) AS tk, "
        "             unnest(CAST(:scs AS boolean[])) AS sc) AS v "
        "WHERE c.ref = v.ref"
    )
    chunk = 10000
    for start in range(0, len(rows), chunk):
        part = rows[start : start + chunk]
        refs = [str(r[0]) for r in part]
        tks = [normalize_title(str(r[1]).strip()).text[:256] for r in part]
        scs = [bool(r[2]) for r in part]
        conn.execute(stmt, {"refs": refs, "tks": tks, "scs": scs})


def upgrade() -> None:
    conn = op.get_bind()

    # 1. tracks.song_key + indexes
    op.add_column("tracks", sa.Column("song_key", sa.String(256), nullable=False, server_default=""))
    _backfill_track_song_keys(conn)
    op.create_index("ix_tracks_song_key", "tracks", ["song_key"])
    op.create_index("ix_tracks_duration_s", "tracks", ["duration_s"])

    # 2. artists.editions_dirty + editions_checked_at
    op.add_column("artists", sa.Column("editions_dirty", sa.Boolean(), nullable=False, server_default="true"))
    op.add_column("artists", sa.Column("editions_checked_at", sa.DateTime(), nullable=True))
    op.create_index(
        "ix_artists_editions_dirty", "artists", ["id"],
        postgresql_where=sa.text("editions_dirty IS TRUE"),
    )

    # 3. catalog_release_refs indexed columns
    op.add_column("catalog_release_refs", sa.Column("title_key", sa.String(256), nullable=True))
    op.add_column("catalog_release_refs", sa.Column("release_day", sa.String(10), nullable=True))
    op.add_column("catalog_release_refs", sa.Column("is_solo", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("catalog_release_refs", sa.Column("has_tracks", sa.Boolean(), nullable=False, server_default="false"))
    _backfill_catalog_release_refs(conn)
    op.create_index(
        "ix_catalog_release_refs_has_tracks", "catalog_release_refs", ["release_id"],
        postgresql_where=sa.text("has_tracks IS TRUE"),
    )
    op.create_index(
        "ix_catalog_release_refs_solo_key", "catalog_release_refs", ["title_key", "release_day"],
        postgresql_where=sa.text("is_solo IS TRUE"),
    )

    # 4. Partial indexes on open tidy_proposals
    op.create_index(
        "ix_tidy_proposals_open_kind", "tidy_proposals", ["kind", "subject_id"],
        postgresql_where=sa.text("state = 'open'"),
    )
    op.create_index(
        "ix_tidy_proposals_open_sure", "tidy_proposals", ["kind", "id"],
        postgresql_where=sa.text("state = 'open' AND sure IS TRUE AND user_id IS NULL"),
    )

    # 5. Telemetry columns on tidy_asked & ai_usage
    op.add_column("tidy_asked", sa.Column("task", sa.String(32), nullable=True))
    op.create_index("ix_tidy_asked_task", "tidy_asked", ["task"])
    op.add_column("ai_usage", sa.Column("task", sa.String(32), nullable=True))
    op.add_column("ai_usage", sa.Column("batch_size", sa.Integer(), nullable=True))
    op.create_index("ix_ai_usage_task", "ai_usage", ["task"])

    # 6. track_lyric_signatures (incremental 64-int MinHash + LSH bands)
    op.create_table(
        "track_lyric_signatures",
        sa.Column("track_id", sa.Integer(), sa.ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("source_hash", sa.String(32), nullable=False),
        sa.Column("word_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("shingle_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("minhash", ARRAY(sa.BigInteger()), nullable=False, server_default="{}"),
        sa.Column("bands", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_track_lyric_signatures_bands", "track_lyric_signatures", ["bands"],
        postgresql_using="gin",
    )

    # 7. tidy_ai_queue (batched LLM queue)
    op.create_table(
        "tidy_ai_queue",
        sa.Column("asked_key", sa.String(64), primary_key=True),
        sa.Column("task", sa.String(32), nullable=False),
        sa.Column("subject_type", sa.String(16), nullable=False),
        sa.Column("subject_id", sa.Integer(), nullable=False),
        sa.Column("question_json", JSONB(), nullable=False),
        sa.Column("meta_json", JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_tidy_ai_queue_subject_id", "tidy_ai_queue", ["subject_id"])
    op.create_index("ix_tidy_ai_queue_task_created", "tidy_ai_queue", ["task", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_tidy_ai_queue_task_created", table_name="tidy_ai_queue")
    op.drop_index("ix_tidy_ai_queue_subject_id", table_name="tidy_ai_queue")
    op.drop_table("tidy_ai_queue")

    op.drop_index("ix_track_lyric_signatures_bands", table_name="track_lyric_signatures")
    op.drop_table("track_lyric_signatures")

    op.drop_index("ix_ai_usage_task", table_name="ai_usage")
    op.drop_column("ai_usage", "batch_size")
    op.drop_column("ai_usage", "task")
    op.drop_index("ix_tidy_asked_task", table_name="tidy_asked")
    op.drop_column("tidy_asked", "task")

    op.drop_index("ix_tidy_proposals_open_sure", table_name="tidy_proposals")
    op.drop_index("ix_tidy_proposals_open_kind", table_name="tidy_proposals")

    op.drop_index("ix_catalog_release_refs_solo_key", table_name="catalog_release_refs")
    op.drop_index("ix_catalog_release_refs_has_tracks", table_name="catalog_release_refs")
    op.drop_column("catalog_release_refs", "has_tracks")
    op.drop_column("catalog_release_refs", "is_solo")
    op.drop_column("catalog_release_refs", "release_day")
    op.drop_column("catalog_release_refs", "title_key")

    op.drop_index("ix_artists_editions_dirty", table_name="artists")
    op.drop_column("artists", "editions_checked_at")
    op.drop_column("artists", "editions_dirty")

    op.drop_index("ix_tracks_duration_s", table_name="tracks")
    op.drop_index("ix_tracks_song_key", table_name="tracks")
    op.drop_column("tracks", "song_key")
