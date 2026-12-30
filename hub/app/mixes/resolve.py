"""Identify recommendation tracks in the library or one of the Hub's catalogs."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import weakref

from sqlalchemy.exc import IntegrityError

from app.catalog import lookup, track_records
from app.catalog.models import STREAMING_CATALOGS, CatalogNotFound, CatalogTrack, split_ref
from app.catalog.track_records import remember_track
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.imports.resolve import Resolution, _remember, _remembered
from app.library.owned import find_owned
from app.mixes.sources import Hit
from app.providers.base import TrackQuery

log = logging.getLogger(__name__)

PARALLEL = 4
GLOBAL_PARALLEL = 12
_global_sems: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()


def _global_sem() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _global_sems.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(GLOBAL_PARALLEL)
        _global_sems[loop] = sem
    return sem


def library_track(t) -> CatalogTrack:
    """Represent a library song in a list of recommendations."""
    if t.ref and t.ref.partition(":")[0] in STREAMING_CATALOGS:
        source, id_ = split_ref(t.ref)
        return CatalogTrack(ref=t.ref, source=source, id=id_, title=t.title,
                            artist=t.artist, artists=[t.artist], album_title=t.album, duration_s=t.duration_s,
                            isrc=t.isrc, explicit=t.explicit, spotify_id=id_ if source == "sp" else None)
    return CatalogTrack(ref=f"nd:{t.nd_song_id}", source="nd", id=str(t.nd_song_id), title=t.title, artist=t.artist,
                        artists=[t.artist], album_title=t.album, duration_s=t.duration_s, isrc=t.isrc,
                        explicit=t.explicit)


def external_id(hit: Hit) -> str:
    if hit.source_id:
        return hit.source_id[:128]
    raw = f"{hit.artist}|{hit.title}".casefold()
    return raw if len(raw) <= 128 else hashlib.sha1(raw.encode()).hexdigest()


async def _search(hit: Hit) -> Resolution:
    match = await lookup.match_track(TrackQuery(artist=hit.artist, title=hit.title, duration_s=hit.duration_s))
    if match is None or match.verdict != "auto":
        return Resolution("not_found", None, round(match.score, 3) if match else None)
    await remember_track(match.track)
    return Resolution("exact", match.track.ref, round(match.score, 3))


async def resolve_hit(source: str, hit: Hit) -> CatalogTrack | None:
    async with session_scope() as s:
        lib = await find_owned(s, artist=hit.artist, title=hit.title, duration_s=hit.duration_s)
        if lib is not None and lib.nd_song_id:
            return library_track(lib)
        known = await _remembered(s, source, "track", external_id(hit))
    if known is None or (known.ref and not lookup.source_available(known.ref)):
        r = await _search(hit)
        with contextlib.suppress(IntegrityError):  # another build remembered the same id meanwhile
            async with session_scope() as s:
                await _remember(s, source, "track", external_id(hit), r)
    else:
        r = Resolution(known.match, known.ref, known.score)
    if r.match not in ("exact",) or not r.ref:
        return None
    return await track_records.catalog_track(r.ref)


async def resolve_hits(source: str, hits: list[Hit]) -> list[CatalogTrack | None]:
    """Each hit's catalog track (None: not found or not sure), in order. A catalog error fails one hit, not all.
    A source id given twice (two seeds' lists share a track) is looked up once."""
    sem = asyncio.Semaphore(PARALLEL)
    gsem = _global_sem()

    async def one(h: Hit) -> CatalogTrack | None:
        if not h.artist or not h.title:
            return None
        async with sem, gsem:
            try:
                return await resolve_hit(source, h)
            except (CatalogNotFound, *EXTERNAL_ERRORS, ValueError) as e:
                log.info("mix: resolve %s - %s (%s): %r", h.artist, h.title, source, e)
                return None

    unique = list({external_id(h): h for h in hits}.values())
    found = dict(zip((external_id(h) for h in unique), await asyncio.gather(*(one(h) for h in unique)), strict=True))
    return [found[external_id(h)] for h in hits]
