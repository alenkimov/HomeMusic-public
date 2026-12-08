"""Replace stored instrumental placeholder lyrics (e.g. NetEase «纯音乐，请欣赏») with instrumental status.

When another real variant already exists for the track, promote the best one; otherwise mark the track
`kind = 'none', source = 'instrumental'` so `tags.sync` replaces any bogus language tag with «без слов».
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from app.lyrics.parse import is_instrumental, plain_of

revision = "30a000000049"
down_revision = "30a000000048"
branch_labels = None
depends_on = None

RANK = {"plain": 1, "synced": 2, "word": 3}
CHUNK = 400


def upgrade() -> None:
    bind = op.get_bind()

    variants = sa.table(
        "lyrics_variants",
        sa.column("id", sa.Integer),
        sa.column("track_id", sa.Integer),
        sa.column("source", sa.String),
        sa.column("kind", sa.String),
        sa.column("lines_json", JSONB),
        sa.column("plain", sa.Text),
    )
    reads = sa.table(
        "lyrics_source_reads",
        sa.column("track_id", sa.Integer),
        sa.column("source", sa.String),
        sa.column("variant_id", sa.Integer),
        sa.column("status", sa.String),
    )
    lyrics = sa.table(
        "lyrics",
        sa.column("track_id", sa.Integer),
        sa.column("variant_id", sa.Integer),
        sa.column("kind", sa.String),
        sa.column("source", sa.String),
        sa.column("lines_json", JSONB),
        sa.column("plain", sa.Text),
        sa.column("search_text", sa.Text),
        sa.column("offset_ms", sa.Integer),
        sa.column("pinned", sa.Boolean),
    )
    translations = sa.table(
        "lyrics_translations",
        sa.column("track_id", sa.Integer),
    )

    short_variants = bind.execute(
        sa.select(variants.c.id, variants.c.track_id, variants.c.lines_json, variants.c.plain).where(
            sa.func.coalesce(sa.func.length(variants.c.plain), 0) <= 200,
            sa.case(
                (
                    sa.func.jsonb_typeof(variants.c.lines_json) == "array",
                    sa.func.jsonb_array_length(variants.c.lines_json),
                ),
                else_=0,
            )
            <= 2,
        )
    ).all()
    bad_variant_ids = [
        vid
        for vid, _tid, lines, plain in short_variants
        if is_instrumental(lines if isinstance(lines, list) else None, plain)
    ]
    bad_set = set(bad_variant_ids)

    # Mark source reads pointing to placeholder variants as `instrumental` instead of `found`.
    for i in range(0, len(bad_variant_ids), CHUNK):
        part = bad_variant_ids[i : i + CHUNK]
        bind.execute(
            reads.update()
            .where(reads.c.variant_id.in_(part))
            .values(variant_id=None, status="instrumental")
        )

    # Find every active `lyrics` row pointing to a placeholder variant or holding an unlinked placeholder.
    affected_tracks: set[int] = set()
    for i in range(0, len(bad_variant_ids), CHUNK):
        part = bad_variant_ids[i : i + CHUNK]
        for (tid,) in bind.execute(sa.select(lyrics.c.track_id).where(lyrics.c.variant_id.in_(part))).all():
            affected_tracks.add(tid)

    unlinked = bind.execute(
        sa.select(lyrics.c.track_id, lyrics.c.lines_json, lyrics.c.plain).where(
            lyrics.c.variant_id.is_(None),
            lyrics.c.kind != "none",
            sa.func.coalesce(sa.func.length(lyrics.c.search_text), 0) <= 200,
        )
    ).all()
    for tid, lines, plain in unlinked:
        if is_instrumental(lines, plain):
            affected_tracks.add(tid)

    # Load any remaining non-placeholder variants for the affected tracks.
    affected_list = sorted(affected_tracks)
    replacements: dict[int, tuple[int, str, str, list | None, str | None]] = {}
    for i in range(0, len(affected_list), CHUNK):
        part = affected_list[i : i + CHUNK]
        rows = bind.execute(
            sa.select(
                variants.c.id,
                variants.c.track_id,
                variants.c.source,
                variants.c.kind,
                variants.c.lines_json,
                variants.c.plain,
            ).where(variants.c.track_id.in_(part))
        ).all()
        for vid, tid, source, kind, lines, plain in rows:
            if vid in bad_set or is_instrumental(lines, plain):
                continue
            prev = replacements.get(tid)
            score = (RANK.get(kind, 0), vid)
            if prev is None or score > (RANK.get(prev[2], 0), prev[0]):
                replacements[tid] = (vid, source, kind, lines, plain)

    no_lyrics_tracks: list[int] = []
    for tid in affected_list:
        alt = replacements.get(tid)
        if alt is not None:
            vid, source, kind, lines, plain = alt
            bind.execute(
                lyrics.update()
                .where(lyrics.c.track_id == tid)
                .values(
                    variant_id=vid,
                    kind=kind,
                    source=source,
                    lines_json=lines,
                    plain=plain,
                    search_text=plain_of(lines, plain).casefold(),
                    offset_ms=0,
                    pinned=False,
                )
            )
        else:
            no_lyrics_tracks.append(tid)

    for i in range(0, len(no_lyrics_tracks), CHUNK):
        part = no_lyrics_tracks[i : i + CHUNK]
        bind.execute(
            lyrics.update()
            .where(lyrics.c.track_id.in_(part))
            .values(
                variant_id=None,
                kind="none",
                source="instrumental",
                lines_json=None,
                plain=None,
                search_text=None,
                offset_ms=0,
                pinned=False,
            )
        )
        bind.execute(translations.delete().where(translations.c.track_id.in_(part)))

    for i in range(0, len(bad_variant_ids), CHUNK):
        part = bad_variant_ids[i : i + CHUNK]
        bind.execute(variants.delete().where(variants.c.id.in_(part)))


def downgrade() -> None:
    pass
