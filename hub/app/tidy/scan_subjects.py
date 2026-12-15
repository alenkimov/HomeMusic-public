"""What the look-through of «Наведение порядка» reads of the library, and what a proposal shows of its subject."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library.artwork import album_cover_url, track_cover_url
from app.models.artists import AlbumArtist, TrackArtist
from app.models.library import Album, Track
from app.models.tidy import TidyProposal
from app.words import count


def subject_cover(t: Track, albums: dict[int, Album]) -> str | None:

    album = albums.get(t.album_id or 0)
    cat = t.catalog or {}
    return track_cover_url(t) or (album_cover_url(album) if album else None) or cat.get("cover_small_url") or cat.get("cover_url")


def track_show(t: Track, albums: dict[int, Album], **more: Any) -> dict[str, Any]:
    return {"what": "Трек", "line": t.artist, "cover": subject_cover(t, albums), "album_id": t.album_id, **more}


def album_show(a: Album, **more: Any) -> dict[str, Any]:
    return {"what": "Альбом", "line": a.album_artist, "cover": album_cover_url(a), "album_id": a.id, **more}


def tracks_word(n: int) -> str:
    return count(n, "трек", "трека", "треков")


async def with_open_proposal(
    s: AsyncSession,
    section: str | None = None,
    track_ids: set[int] | None = None,
    *,
    kind: str | None = None,
) -> set[tuple[str, int]]:
    query = select(TidyProposal.subject_type, TidyProposal.subject_id).where(TidyProposal.state == "open")
    if section is not None:
        query = query.where(TidyProposal.section == section)
    if kind is not None:
        query = query.where(TidyProposal.kind == kind)
    if track_ids is not None:
        if not track_ids:
            return set()
        query = query.where(TidyProposal.subject_type == "track", TidyProposal.subject_id.in_(track_ids))
    rows = (await s.execute(query)).all()
    return {(t, i) for t, i in rows}


async def albums_of(s: AsyncSession, tracks: Iterable[Track] | None = None) -> dict[int, Album]:
    if tracks is not None:
        ids = {t.album_id for t in tracks if t.album_id is not None}
        if not ids:
            return {}
        out: dict[int, Album] = {}
        id_list = list(ids)
        for start in range(0, len(id_list), 500):
            for a in await s.scalars(select(Album).where(Album.id.in_(id_list[start : start + 500]))):
                out[a.id] = a
        return out
    out: dict[int, Album] = {}
    last_id = 0
    while True:
        chunk = list(await s.scalars(select(Album).where(Album.id > last_id).order_by(Album.id).limit(2500)))
        if not chunk:
            break
        last_id = chunk[-1].id
        for a in chunk:
            out[a.id] = a
    return out


async def music_counts(s: AsyncSession) -> dict[int, int]:
    """Artist -> how many tracks they are credited on (the artists with music only)."""
    counts = dict((await s.execute(select(TrackArtist.artist_id, func.count(TrackArtist.track_id))
                                   .group_by(TrackArtist.artist_id))).all())
    for artist_id in (await s.execute(select(AlbumArtist.artist_id).distinct())).scalars():
        counts.setdefault(artist_id, 0)
    return counts


async def named_freely(s: AsyncSession, track_id: int | None = None) -> list[Track]:
    """The tracks whose names may be put right: not the ones a listener named by hand. A name «Наведение порядка»
    gave is not theirs — the next look-through may put it right further (a note gone, then the Cyrillic)."""
    edits = select(TidyProposal.subject_id, TidyProposal.to_json["name"].astext).where(
        TidyProposal.subject_type == "track", TidyProposal.state == "accepted", TidyProposal.kind.in_(("title", "cyrillic")))
    if track_id is not None:
        edits = edits.where(TidyProposal.subject_id == track_id)
        ours = set((await s.execute(edits)).all())
        return [t for t in await s.scalars(select(Track).where(Track.id == track_id))
                if t.renamed_at is None or (t.id, t.title) in ours]
    ours = set((await s.execute(edits)).all())
    out: list[Track] = []
    last_id = 0
    while True:
        chunk = list(await s.scalars(select(Track).where(Track.id > last_id).order_by(Track.id).limit(2500)))
        if not chunk:
            break
        last_id = chunk[-1].id
        for t in chunk:
            if t.renamed_at is None or (t.id, t.title) in ours:
                out.append(t)
    return out


async def first_artist(s: AsyncSession, track_ids: set[int] | None = None) -> dict[int, int]:
    """Track -> whose it is (the first of its artists)."""
    if track_ids is not None:
        if not track_ids:
            return {}
        out: dict[int, int] = {}
        id_list = list(track_ids)
        for start in range(0, len(id_list), 500):
            chunk = id_list[start : start + 500]
            out.update((await s.execute(
                select(TrackArtist.track_id, TrackArtist.artist_id)
                .where(TrackArtist.position == 0, TrackArtist.track_id.in_(chunk))
            )).all())
        return out
    return dict((await s.execute(select(TrackArtist.track_id, TrackArtist.artist_id).where(TrackArtist.position == 0))).all())


async def track_artists(s: AsyncSession, track_ids: set[int] | None = None) -> dict[int, set[int]]:
    """Track -> set of ALL credited artist IDs (all positions, not only position 0)."""
    out: dict[int, set[int]] = {}
    if track_ids is not None:
        if not track_ids:
            return out
        id_list = list(track_ids)
        for start in range(0, len(id_list), 500):
            chunk = id_list[start : start + 500]
            for tid, aid in (await s.execute(
                select(TrackArtist.track_id, TrackArtist.artist_id).where(TrackArtist.track_id.in_(chunk))
            )).all():
                out.setdefault(tid, set()).add(aid)
        return out
    for tid, aid in (await s.execute(select(TrackArtist.track_id, TrackArtist.artist_id))).all():
        out.setdefault(tid, set()).add(aid)
    return out
