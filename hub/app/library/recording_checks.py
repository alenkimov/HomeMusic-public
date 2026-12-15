"""Recording and current main-file evidence from the library."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections
from app.catalog.identity import recording
from app.identity.recordings import SAME_AUDIO, SIMILAR_AUDIO, Comparison, Recording, compare
from app.library import acoustic
from app.library.files import mains
from app.matching.normalize import clean_isrc, normalize_title
from app.models.artists import Artist, TrackArtist
from app.models.library import RecordingLikeness, SongTrack, Track, TrackFile, TrackIsrc

_OST_TAIL_RE = re.compile(
    r"\s*[\(\[]\s*(?:from\s+[\"«'].*?[\"»']|from\s+the\s+.*?|original\s+(?:motion\s+picture\s+)?soundtrack"
    r"|ost|из\s+(?:к/ф|м/ф|т/с|фильма|сериала|мультфильма|игры)\b.*?)[\)\]]",
    re.I,
)


def benign_title_match(left_title: str, right_title: str) -> bool:
    """True when two titles match after stripping non-version soundtrack/OST parentheticals."""
    a = normalize_title(_OST_TAIL_RE.sub("", left_title or "").strip())
    b = normalize_title(_OST_TAIL_RE.sub("", right_title or "").strip())
    if a.truncated or b.truncated or not a.text:
        return False
    return a.text == b.text or (bool(a.latin) and a.latin == b.latin)


def confirmed_duplicate(evidence: Comparison, *, left_title: str = "", right_title: str = "") -> bool:
    if evidence.same_recording and (evidence.title_matches or evidence.same_ref):
        return True
    if not evidence.conflicts and evidence.sound is not None and evidence.sound >= SAME_AUDIO:
        if evidence.same_code and evidence.artist_similarity >= 0.85:
            return True
        if evidence.artist_similarity >= 0.92 and (
            evidence.title_matches or (left_title and right_title and benign_title_match(left_title, right_title))
        ):
            return True
    return False


def review_pair(
    evidence: Comparison, *, related: bool = False, left_title: str = "", right_title: str = "",
) -> str | None:
    if related:
        if evidence.sound is not None and evidence.sound >= SAME_AUDIO and evidence.conflicts:
            return "listen"
        return None
    if confirmed_duplicate(evidence, left_title=left_title, right_title=right_title):
        return "double"
    if evidence.same_code or (evidence.sound is not None and evidence.sound >= SIMILAR_AUDIO):
        return "listen"
    return None


async def recording_codes(s: AsyncSession, ids: set[int] | None = None) -> dict[int, set[str]]:
    codes: dict[int, set[str]] = defaultdict(set)
    for ident, field, extra in (
        (Track.id, Track.isrc, ()),
        (TrackIsrc.track_id, TrackIsrc.isrc, (TrackIsrc.censored.is_(False),)),
    ):
        query = select(ident, field).where(field.is_not(None), *extra)
        if ids is not None:
            query = query.where(ident.in_(ids))
        for track_id, raw in await s.execute(query):
            if code := clean_isrc(raw):
                codes[track_id].add(code)
    return codes


async def code_peers(s: AsyncSession, track_id: int) -> set[int]:
    codes = (await recording_codes(s, {track_id})).get(track_id, set())
    if not codes:
        return set()
    direct = set(await s.scalars(select(Track.id).where(Track.isrc.in_(codes))))
    aliases = set(await s.scalars(
        select(TrackIsrc.track_id).where(TrackIsrc.isrc.in_(codes), TrackIsrc.censored.is_(False))
    ))
    return (direct | aliases) - {track_id}


async def library_recordings(s: AsyncSession, tracks: dict[int, Track], codes: dict[int, set[str]]) -> dict[int, Recording]:
    credited: dict[int, list[str]] = defaultdict(list)
    refs: dict[int, set[str]] = defaultdict(set)
    rows = await s.execute(select(TrackArtist.track_id, Artist.id, Artist.name).join(Artist)
                           .where(TrackArtist.track_id.in_(tracks)).order_by(TrackArtist.position))
    for track_id, artist_id, name in rows:
        credited[track_id].append(name)
        refs[track_id].add(f"hm:{artist_id}")
    titles = await corrections.track_edits(s, [t.ref for t in tracks.values() if t.ref])
    labels = dict((await s.execute(select(SongTrack.track_id, SongTrack.label)
                                  .where(SongTrack.track_id.in_(tracks)))).all())
    facts = {}
    for ident, track in tracks.items():
        fact = recording(track, credited=credited[ident], codes=tuple(codes.get(ident, ())))
        fixed = titles.get(track.ref)
        title = fixed.value if fixed and fact.title in (fixed.before, fixed.value) else fact.title
        facts[ident] = replace(fact, title=title, version=labels.get(ident) or fact.version,
                               artist_refs=frozenset(refs[ident]))
    return facts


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
        return await asyncio.to_thread(acoustic.likeness, chroma[left.id], chroma[right.id])
    return None


async def duplicate_confirmed(s: AsyncSession, left: int, right: int) -> bool:
    ids = {left, right}
    files = await mains(s, ids)
    tracks = {track.id: track for track in await s.scalars(select(Track).where(Track.id.in_(ids)))}
    if len(files) != 2 or len(tracks) != 2:
        return False
    codes = await recording_codes(s, ids)
    facts = await library_recordings(s, tracks, codes)
    likeness = await file_likeness(s, files[left], files[right])
    evidence = compare(facts[left], facts[right], sound=likeness)
    return confirmed_duplicate(evidence, left_title=facts[left].title, right_title=facts[right].title)


async def duplicate_evidence(s: AsyncSession, left: int, right: int) -> Comparison | None:
    ids = {left, right}
    files = await mains(s, ids)
    tracks = {track.id: track for track in await s.scalars(select(Track).where(Track.id.in_(ids)))}
    if len(files) != 2 or len(tracks) != 2:
        return None
    codes = await recording_codes(s, ids)
    facts = await library_recordings(s, tracks, codes)
    likeness = await file_likeness(s, files[left], files[right])
    return compare(facts[left], facts[right], sound=likeness)
