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


async def with_open_proposal(s: AsyncSession, section: str, track_ids: set[int] | None = None) -> set[tuple[str, int]]:
    query = select(TidyProposal.subject_type, TidyProposal.subject_id).where(
        TidyProposal.section == section, TidyProposal.state == "open",
    )
    if track_ids is not None:
        query = query.where(TidyProposal.subject_type == "track", TidyProposal.subject_id.in_(track_ids))
    rows = (await s.execute(query)).all()
    return {(t, i) for t, i in rows}


async def albums_of(s: AsyncSession, tracks: Iterable[Track] | None = None) -> dict[int, Album]:
    query = select(Album)
    if tracks is not None:
        query = query.where(Album.id.in_({t.album_id for t in tracks if t.album_id is not None}))
    return {a.id: a for a in await s.scalars(query)}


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
    query = select(Track)
    if track_id is not None:
        edits = edits.where(TidyProposal.subject_id == track_id)
        query = query.where(Track.id == track_id)
    ours = set((await s.execute(edits)).all())
    return [t for t in await s.scalars(query)
            if t.renamed_at is None or (t.id, t.title) in ours]


async def first_artist(s: AsyncSession) -> dict[int, int]:
    """Track -> whose it is (the first of its artists)."""
    return dict((await s.execute(select(TrackArtist.track_id, TrackArtist.artist_id).where(TrackArtist.position == 0))).all())
