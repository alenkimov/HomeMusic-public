"""The library's songs a query finds, by every name a track, its artists and its album go by."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import album_names
from app.library.artists import fold
from app.models.artists import ArtistName, TrackArtist
from app.models.library import AlbumName, Track, TrackFile, TrackName

_CHUNK = 2000


def _word_matches(word: str):
    return or_(
        Track.search_folded.contains(word, autoescape=True),
        exists(select(1).where(TrackName.track_id == Track.id, TrackName.folded.contains(word, autoescape=True))),
        exists(select(1).where(AlbumName.album_id == Track.album_id, AlbumName.folded.contains(word, autoescape=True))),
        exists(
            select(1)
            .select_from(TrackArtist)
            .join(ArtistName, ArtistName.artist_id == TrackArtist.artist_id)
            .where(TrackArtist.track_id == Track.id, ArtistName.folded.contains(word, autoescape=True))
        ),
    )


async def found(s: AsyncSession, q: str, limit: int = 20, *, among: Iterable[int] | None = None) -> list[tuple[Track, list[str]]]:
    """The library's songs a query finds — tracks that have a file — by a track's name and its other names, its
    artists in every spelling, its album; Cyrillic and Latin read as one. With each: the other names and spellings
    it was found by (none: by what the row shows). `among`: these tracks are looked through instead, with a file
    or without one (what a listener keeps in their playlists)."""
    words = fold(q).split()
    if not words:
        return []
    conds = [_word_matches(w) for w in words]
    base = select(Track.id, Track.artist, Track.title, Track.album, Track.album_id, Track.catalog["title"].as_string())
    matched: list[tuple[int, str, str, str | None, int | None, str | None]] = []
    if among is None:
        has_file = exists(select(1).where(TrackFile.track_id == Track.id))
        matched = list((await s.execute(base.where(has_file, *conds))).tuples().all())
    else:
        ids = list(dict.fromkeys(among))
        for k in range(0, len(ids), _CHUNK):
            chunk = ids[k:k + _CHUNK]
            matched.extend((await s.execute(base.where(Track.id.in_(chunk), *conds))).tuples().all())
    if not matched:
        return []

    matched_ids = [r[0] for r in matched]
    album_ids = sorted({r[4] for r in matched if r[4] is not None})

    other: dict[int, list[str]] = {}
    spelt: dict[int, list[str]] = {}
    for k in range(0, len(matched_ids), _CHUNK):
        chunk = matched_ids[k:k + _CHUNK]
        for tid, name in (await s.execute(select(TrackName.track_id, TrackName.name).where(TrackName.track_id.in_(chunk)))).all():
            other.setdefault(tid, []).append(name)
        for tid, name in (await s.execute(
            select(TrackArtist.track_id, ArtistName.name)
            .join(ArtistName, ArtistName.artist_id == TrackArtist.artist_id)
            .where(TrackArtist.track_id.in_(chunk))
            .order_by(TrackArtist.track_id, TrackArtist.position, ArtistName.id)
        )).all():
            spelt.setdefault(tid, []).append(name)

    album_titles = await album_names.listed(s, album_ids) if album_ids else {}

    hits: list[tuple[int, int, list[str]]] = []
    for tid, artist, title, album, album_id, cat_title in matched:
        shown_ = fold(f"{artist} {title} {album or ''}")
        also = [*other.get(tid, []), *([cat_title] if cat_title else [])]
        if album_id is not None:
            also.extend(row.name for row in album_titles.get(album_id, []))
        also.extend(spelt.get(tid, []))
        folded = [(n, fold(n)) for n in also]
        if not all(w in shown_ or any(w in f for _, f in folded) for w in words):
            continue
        told: list[str] = []
        for n, f in folded:
            if any(w in f and w not in shown_ for w in words) and n not in told:
                told.append(n)
        # a name that begins with the query before one that only has it inside; what the row shows before the rest
        hits.append((int(bool(told)) * 2 + int(not fold(title).startswith(words[0])), tid, told))
    hits.sort(key=lambda h: h[0])
    top = hits[:limit]
    if not top:
        return []
    tracks = {t.id: t for t in (await s.execute(select(Track).where(Track.id.in_([tid for _, tid, _ in top])))).scalars()}
    return [(tracks[tid], told) for _, tid, told in top if tid in tracks]
