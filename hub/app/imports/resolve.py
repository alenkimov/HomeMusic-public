"""Matching an import's rows against the library and the catalog, the way the assistant does it (`match_catalog`,
duration ±3 s, the album as a hint), but quietly and in batches.

Verdicts: `owned` — in the library already; `exact` — a confident catalog match (goes to work without asking);
`probable` — a weaker one (goes to work too, but the report lists it); `not_found` — waits for the user.
What a service id turned out to be is kept in `source_map` for every user: a second import of the same
songs barely searches. The library is checked every time (it changes), the catalog once. No database connection
is held while the catalog or a source is asked: their caches take connections of their own.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import lookup
from app.catalog.models import CatalogTrack, make_ref
from app.config import get_settings
from app.db import session_scope
from app.library.owned import find_owned
from app.library.tracks import by_ref
from app.matching.normalize import has_cyrillic, isrc_conflicts, normalize_title
from app.matching.score import MIN_TRACK_TITLE_SIMILARITY, score, title_sim
from app.matching.select import classify_scores, rank_candidates
from app.models import SourceMap, Track, utcnow
from app.providers.base import TrackQuery
from app.services import svc

log = logging.getLogger(__name__)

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


async def owned_track(s: AsyncSession, raw: dict[str, Any], ref: str | None = None) -> Track | None:
    catalog = raw.get("catalog") or {}
    return await find_owned(s, artist=raw.get("artist") or "", title=raw.get("title") or "",
                            duration_s=raw.get("duration_s"), isrc=raw.get("isrc") or catalog.get("isrc"),
                            catalog_ref=ref or catalog.get("ref"))


def track_query(raw: dict[str, Any]) -> TrackQuery:
    artist, title = raw.get("artist") or "", raw.get("title") or ""
    main = (raw.get("artists") or [artist])[0]
    return TrackQuery(artist=main or artist, title=title, album=raw.get("album"), duration_s=raw.get("duration_s"),
                      isrc=raw.get("isrc") or (raw.get("catalog") or {}).get("isrc"), explicit=raw.get("explicit"))


async def catalog_track(raw: dict[str, Any]) -> Resolution:
    cfg = get_settings().cfg.matching
    q = track_query(raw)
    best = await lookup.match_track(q, credited=raw.get("artists"))
    if best is not None and best.verdict != "not_found":
        return Resolution(VERDICT[best.verdict], best.track.ref, round(best.score, 3), catalog=best.track)
    if has_cyrillic(q.artist + q.title) and (hm := svc.providers.get("hitmoz")) is not None:
        try:
            title = normalize_title(q.title)
            candidates = [c for c in await hm.search(q, limit=5)
                          if title_sim(title, normalize_title(c.title)) >= MIN_TRACK_TITLE_SIMILARITY]
            ranked = rank_candidates(q, candidates, cfg)
        except Exception as e:
            log.info("import: hitmoz search failed for %s - %s: %r", q.artist, q.title, e)
            ranked = []
        if ranked and ranked[0].score >= cfg.auto_threshold:
            c = ranked[0]
            track = CatalogTrack(ref=make_ref("hm", c.provider_id), source="hm", id=c.provider_id,
                                 title=c.title, artist=c.artist, duration_s=c.duration_s, album_title=c.album)
            return Resolution("probable", track.ref, round(c.score, 3), catalog=track)
    return Resolution("not_found", None, round(best.score, 3) if best else None)


async def resolve_track(source: str, external_id: str, raw: dict[str, Any]) -> Resolution:
    from app.mixes.resolve import remember_track, remembered_track

    record = raw.get("catalog") if source == "spotify" else None
    async with session_scope() as s:
        lib = await owned_track(s, raw)
        known = await _remembered(s, source, "track", external_id) if lib is None and not record else None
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
        if known is not None and known.ref and (cached := await remembered_track(known.ref)) is not None:
            valid = lookup.best_track_match(q, [cached], raw.get("artists") or [q.artist])
            if valid and valid.verdict != "not_found":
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
            if (lib is None and q.isrc and (linked := await by_ref(s, r.ref)) is not None
                    and isrc_conflicts(q.isrc, linked.isrc)):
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
