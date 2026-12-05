"""The library's songs a query finds, by every name a track, its artists and its album go by."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import album_names
from app.library.artists import fold
from app.models.artists import ArtistName, TrackArtist
from app.models.library import Track, TrackFile, TrackName


async def found(s: AsyncSession, q: str, limit: int = 20, *, among: Iterable[int] | None = None) -> list[tuple[Track, list[str]]]:
    """The library's songs a query finds — tracks that have a file — by a track's name and its other names, its
    artists in every spelling, its album; Cyrillic and Latin read as one. With each: the other names and spellings
    it was found by (none: by what the row shows). `among`: these tracks are looked through instead, with a file
    or without one (what a listener keeps in their playlists)."""
    words = fold(q).split()
    if not words:
        return []
    other: dict[int, list[str]] = {}
    for tid, n in (await s.execute(select(TrackName.track_id, TrackName.name))).all():
        other.setdefault(tid, []).append(n)

    album_titles = await album_names.listed(s)
    spelt: dict[int, list[str]] = {}  # an artist -> every spelling of theirs
    for aid, n in (await s.execute(select(ArtistName.artist_id, ArtistName.name))).all():
        spelt.setdefault(aid, []).append(n)
    by: dict[int, list[int]] = {}  # a track -> who it is by
    for tid, aid in (await s.execute(select(TrackArtist.track_id, TrackArtist.artist_id).order_by(TrackArtist.position))).all():
        by.setdefault(tid, []).append(aid)
    has_file = select(TrackFile.id).where(TrackFile.track_id == Track.id).exists()
    hits: list[tuple[int, Track, list[str]]] = []
    ids = None if among is None else list(dict.fromkeys(among))
    rows: list[Track] = []
    if ids is None:
        rows = list((await s.execute(select(Track).where(has_file))).scalars())
    for k in range(0, len(ids or []), 500):
        rows += list((await s.execute(select(Track).where(Track.id.in_(ids[k:k + 500])))).scalars())  # type: ignore[index]
    for t in rows:
        shown_ = fold(f"{t.artist} {t.title} {t.album or ''}")
        also = [*other.get(t.id, []), *([(t.catalog or {}).get("title")] if (t.catalog or {}).get("title") else [])]
        also.extend(row.name for row in album_titles.get(t.album_id, []))
        for aid in by.get(t.id, []):
            also += spelt.get(aid, [])
        folded = [(n, fold(n)) for n in also]
        if not all(w in shown_ or any(w in f for _, f in folded) for w in words):
            continue
        told = []
        for n, f in folded:
            if any(w in f and w not in shown_ for w in words) and n not in told:
                told.append(n)
        # a name that begins with the query before one that only has it inside; what the row shows before the rest
        hits.append((int(bool(told)) * 2 + int(not fold(t.title).startswith(words[0])), t, told))
    hits.sort(key=lambda h: h[0])
    return [(t, told) for _, t, told in hits[:limit]]
