"""Matching an import's rows against the library and the catalog, the way the assistant does it (`match_catalog`,
duration ±3 s, the album as a hint), but quietly and in batches.

An uncertain recording stays unresolved and waits for a file chosen by the listener.
What a service id turned out to be is kept in `source_map` for every user: a second import of the same
songs barely searches. The library is checked every time (it changes), the catalog once. No database connection
is held while the catalog or a source is asked: their caches take connections of their own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import lookup
from app.catalog.identity import recording_evidence
from app.catalog.models import CatalogTrack
from app.catalog.track_records import remember_track, remembered_track
from app.config import get_settings
from app.db import session_scope
from app.library.credits import split_artists
from app.library.files import main_of
from app.library.owned import find_owned
from app.library.tracks import by_ref
from app.matching.normalize import (
    clean_isrc,
    isrc_conflicts,
    normalize_artist,
    normalize_title,
    same_version,
    version_kind,
)
from app.matching.score import artist_sim, score
from app.matching.select import classify_scores
from app.models.base import utcnow
from app.models.imports import SourceMap
from app.models.library import Track
from app.providers.base import TrackQuery

VERDICT = {"auto": "exact", "confirm": "probable", "not_found": "not_found"}
NOT_FOUND_TTL_DAYS = 7  # a catalog miss is looked up again after this long (catalogs and sources grow)


@dataclass
class Resolution:
    match: str  # owned/exact/probable/not_found
    ref: str | None = None
    score: float | None = None
    track: Track | None = None  # owned
    catalog: CatalogTrack | None = None  # the catalog's record of the track, where it was just found


async def _remembered(s: AsyncSession, source: str, kind: str, external_id: str) -> SourceMap | None:
    row = await s.get(SourceMap, (source, kind, external_id))
    if row is None:
        return None
    if row.match == "not_found" and (utcnow() - row.updated_at).days >= NOT_FOUND_TTL_DAYS:
        return None
    return row


async def _remember(s: AsyncSession, source: str, kind: str, external_id: str, r: Resolution) -> None:
    # The same song can be resolved concurrently from likes and a playlist (or two users).
    stmt = insert(SourceMap).values(source=source, kind=kind, external_id=external_id,
                                    ref=r.ref, match=r.match, score=r.score, updated_at=utcnow())
    await s.execute(stmt.on_conflict_do_update(
        index_elements=[SourceMap.source, SourceMap.kind, SourceMap.external_id],
        set_={name: getattr(stmt.excluded, name) for name in ("ref", "match", "score", "updated_at")},
    ))


async def owned_track(s: AsyncSession, raw: dict[str, Any], ref: str | None = None, *,
                      source_key: tuple[str, str] | None = None) -> Track | None:
    if source_key:
        source, external_id = source_key
        known = await _remembered(s, source, "track", external_id)
        if known and known.ref and known.ref.startswith("lib:"):
            target = await by_ref(s, known.ref)
            return target if target and (await main_of(s, target.id)) is not None else None
    catalog = raw.get("catalog") or {}
    q = track_query(raw)
    return await find_owned(s, artist=q.artist, title=q.title, duration_s=q.duration_s, isrc=q.isrc,
                            catalog_ref=ref or catalog.get("ref"), explicit=q.explicit,
                            credited=tuple(raw.get("artists") or ()))


def track_query(raw: dict[str, Any]) -> TrackQuery:
    artist, title = raw.get("artist") or "", raw.get("title") or ""
    main = (raw.get("artists") or [artist])[0]
    return TrackQuery(artist=main or artist, title=title, album=raw.get("album"), duration_s=raw.get("duration_s"),
                      isrc=raw.get("isrc") or (raw.get("catalog") or {}).get("isrc"), explicit=raw.get("explicit"))


OBVIOUS_ARTIST_SIM = 0.95
OBVIOUS_DURATION_S = 3
_GENERIC_ARTISTS = frozenset({"various artists", "various", "va", "unknown", "unknown artist"})


def is_obvious_match(
    q: TrackQuery,
    *,
    title: str,
    artist: str,
    version: str | None = None,
    duration_s: int | None = None,
    isrc: str | None = None,
    credited: tuple[str, ...] = (),
    incoming_artists: tuple[str, ...] = (),
    max_duration_delta_s: int = OBVIOUS_DURATION_S,
) -> bool:
    """True when an import row matches a single track on normalized title, compatible version, artist >=0.95
    (across primary or co-credited artists, ignoring generic `Various Artists`), duration within `max_duration_delta_s`,
    and no ISRC conflict (or shares an exact ISRC with matching title, version, and duration)."""
    left, right = normalize_title(q.title), normalize_title(title)
    if left.truncated or right.truncated or not left.text:
        return False
    if left.text != right.text and not (left.latin and left.latin == right.latin):
        return False
    right_ver = right.version if version_kind(right.version) is not None else (version or right.version)
    if not same_version(left.version, right_ver):
        return False
    if isrc_conflicts(q.isrc, isrc):
        return False
    if q.duration_s is not None and duration_s is not None and abs(q.duration_s - duration_s) > max_duration_delta_s:
        return False
    inc_raw = tuple(dict.fromkeys([q.artist, *split_artists(q.artist), *incoming_artists]))
    inc_norms = [
        normalize_artist(nm) for nm in inc_raw
        if nm and nm.strip().casefold() not in _GENERIC_ARTISTS
    ]
    lib_raw = tuple(dict.fromkeys([artist, *split_artists(artist), *credited]))
    lib_norms = [
        normalize_artist(nm) for nm in lib_raw
        if nm and nm.strip().casefold() not in _GENERIC_ARTISTS
    ]
    if not inc_norms or not lib_norms:
        return False
    best_art = max((artist_sim(ia, la) for ia in inc_norms for la in lib_norms), default=0.0)
    q_code, lib_code = clean_isrc(q.isrc), clean_isrc(isrc)
    if q_code and q_code == lib_code:
        return best_art >= 0.80
    if q.duration_s is None or duration_s is None:
        return best_art >= 0.98 and left.text == right.text
    return best_art >= OBVIOUS_ARTIST_SIM


async def catalog_track(raw: dict[str, Any]) -> Resolution:
    q = track_query(raw)
    best = await lookup.match_track(q, credited=raw.get("artists"))
    if best is not None and best.verdict == "auto":
        return Resolution("exact", best.track.ref, round(best.score, 3), catalog=best.track)
    if best is not None and best.verdict == "confirm" and is_obvious_match(
        q,
        title=best.track.title,
        artist=best.track.artist,
        duration_s=best.track.duration_s,
        isrc=best.track.isrc,
        credited=tuple(best.track.artists or ()),
    ):
        return Resolution("exact", best.track.ref, round(best.score, 3), catalog=best.track)
    return Resolution("not_found", None, round(best.score, 3) if best else None)


async def resolve_track(source: str, external_id: str, raw: dict[str, Any]) -> Resolution:
    record = raw.get("catalog") if source == "spotify" else None
    async with session_scope() as s:
        known = await _remembered(s, source, "track", external_id)
        if known and known.ref and known.ref.startswith("lib:") and (target := await by_ref(s, known.ref)):
            has_file = (await main_of(s, target.id)) is not None
            return Resolution("owned" if has_file else "not_found", target.ref, 1.0, target)
        lib = await owned_track(s, raw)
    if lib is not None:
        return Resolution("owned", lib.ref, 1.0, lib)
    q = track_query(raw)
    if record:
        c = CatalogTrack.model_validate(record)
        r = Resolution("exact", c.ref, 1.0, catalog=c)
    else:
        if known is not None and known.match == "not_found":
            return Resolution("not_found", score=known.score)
        r = None
        # Cached verdicts can predate the checks for conflicting codes and weak title evidence.
        if known is not None and known.match == "exact" and known.ref and (cached := await remembered_track(known.ref)) is not None:
            valid = lookup.best_track_match(q, [cached], raw.get("artists") or [q.artist])
            if valid and valid.verdict == "auto":
                r = Resolution(known.match, known.ref, known.score)
        if r is None:
            r = await catalog_track(raw)
    if r.catalog is not None or r.match == "not_found":
        async with session_scope() as s:
            await _remember(s, source, "track", external_id, r)
            if r.catalog is not None:
                await remember_track(r.catalog, s)
    if r.ref:
        async with session_scope() as s:
            lib = await owned_track(s, raw, r.ref)
            if lib is None and (linked := await by_ref(s, r.ref)) is not None:
                if recording_evidence(q, linked, credited=raw.get("artists") or ()).conflicts:
                    return Resolution("not_found")
        if lib is not None:
            return Resolution("owned", r.ref, 1.0, lib)
    return r


async def resolve_album(source: str, external_id: str, raw: dict[str, Any]) -> Resolution:
    async with session_scope() as s:
        known = await _remembered(s, source, "album", external_id)
    if known is not None:
        return Resolution(known.match, known.ref, known.score)
    cfg = get_settings().cfg.matching
    r = Resolution("not_found")
    artist, title = raw.get("artist") or "", raw.get("title") or ""
    albums = await lookup.search(f"{artist} {title}".strip(), kinds=("album",), limit=5)
    scored = sorted(((score(artist, title, a.artist, a.title).total, a) for a in albums.albums), key=lambda x: -x[0])
    if scored:
        best, album = scored[0]
        verdict = VERDICT[classify_scores([value for value, a in scored if a.source == album.source], cfg)]
        if verdict != "not_found":
            r = Resolution(verdict, album.ref, round(best, 3))
    async with session_scope() as s:
        await _remember(s, source, "album", external_id, r)
    return r


async def resolve_artist(source: str, external_id: str, raw: dict[str, Any]) -> Resolution:
    async with session_scope() as s:
        known = await _remembered(s, source, "artist", external_id)
    if known is not None:
        return Resolution(known.match, known.ref, known.score)
    r = Resolution("not_found")
    name = raw.get("name") or ""
    if name:
        results = await lookup.search(name, kinds=("artist",), limit=5)
        if artist := lookup.named_artist(name, results.artists):
            r = Resolution("exact", artist.ref, 1.0)
    async with session_scope() as s:
        await _remember(s, source, "artist", external_id, r)
    return r
