"""Recording and current main-file evidence from the library."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.identity import recording
from app.identity.recordings import Comparison, Recording, compare
from app.library.files import mains
from app.matching.normalize import clean_isrc
from app.models import Artist, RecordingLikeness, Track, TrackArtist, TrackFile, TrackIsrc


def confirmed_duplicate(evidence: Comparison) -> bool:
    return evidence.same_recording and (evidence.title_matches or evidence.same_ref)


async def recording_codes(s: AsyncSession) -> dict[int, set[str]]:
    codes: dict[int, set[str]] = defaultdict(set)
    queries = (select(Track.id, Track.isrc).where(Track.isrc.is_not(None)),
               select(TrackIsrc.track_id, TrackIsrc.isrc))
    for query in queries:
        for track_id, raw in await s.execute(query):
            if code := clean_isrc(raw):
                codes[track_id].add(code)
    return codes


async def library_recordings(s: AsyncSession, tracks: dict[int, Track], codes: dict[int, set[str]]) -> dict[int, Recording]:
    credited: dict[int, list[str]] = defaultdict(list)
    refs: dict[int, set[str]] = defaultdict(set)
    rows = await s.execute(select(TrackArtist.track_id, Artist.id, Artist.name).join(Artist)
                           .where(TrackArtist.track_id.in_(tracks)).order_by(TrackArtist.position))
    for track_id, artist_id, name in rows:
        credited[track_id].append(name)
        refs[track_id].add(f"hm:{artist_id}")
    return {i: replace(recording(track, credited=credited[i], codes=tuple(codes.get(i, ()))),
                       artist_refs=frozenset(refs[i])) for i, track in tracks.items()}


async def file_likeness(s: AsyncSession, left: TrackFile, right: TrackFile) -> float | None:
    stored = await s.scalar(select(RecordingLikeness.likeness).where(
        RecordingLikeness.file_a == min(left.id, right.id), RecordingLikeness.file_b == max(left.id, right.id),
    ))
    if stored is not None:
        return stored
    chroma = dict((await s.execute(select(TrackFile.id, TrackFile.chroma).where(
        TrackFile.id.in_((left.id, right.id)),
    ))).all())
    if chroma.get(left.id) and chroma.get(right.id):
        from app.library.acoustic import likeness

        return await asyncio.to_thread(likeness, chroma[left.id], chroma[right.id])
    return None


async def duplicate_evidence(s: AsyncSession, left: int, right: int) -> Comparison | None:
    ids = {left, right}
    files = await mains(s, ids)
    tracks = {track.id: track for track in await s.scalars(select(Track).where(Track.id.in_(ids)))}
    if len(files) != 2 or len(tracks) != 2:
        return None
    codes: dict[int, set[str]] = defaultdict(set)
    for track_id, code in await s.execute(select(TrackIsrc.track_id, TrackIsrc.isrc).where(TrackIsrc.track_id.in_(ids))):
        codes[track_id].add(code)
    facts = await library_recordings(s, tracks, codes)
    likeness = await file_likeness(s, files[left], files[right])
    return compare(facts[left], facts[right], sound=likeness)
