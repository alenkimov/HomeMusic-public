"""The catalog's record of a track as the Hub keeps it: read once from the catalog it is of, then from what was kept."""

from __future__ import annotations

import logging

from app.catalog.cache import cache_get, cache_put, cache_set
from app.catalog.models import STREAMING_CATALOGS, CatalogNotFound, CatalogTrack, split_ref
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.library.tracks import by_ref
from app.services import svc

log = logging.getLogger(__name__)

TRACK_TTL_S = 30 * 86400


async def remember_track(t: CatalogTrack, s=None) -> None:
    """Keep the catalog's record of a track (`s`: within this transaction)."""
    if s is not None:
        await cache_put(s, f"mix:track:{t.ref}", t.model_dump(mode="json"), TRACK_TTL_S)
    else:
        await cache_set(f"mix:track:{t.ref}", t.model_dump(mode="json"), TRACK_TTL_S)


async def remembered_track(ref: str) -> CatalogTrack | None:
    """The catalog record of a track as the Hub has kept it (`remember_track`); the catalog is not asked."""
    hit = await cache_get(f"mix:track:{ref}")
    return CatalogTrack.model_validate(hit) if hit is not None else None


async def catalog_track(ref: str) -> CatalogTrack | None:
    """The catalog's record of a track (a source's match remembered, else read from the catalog it is of)."""
    if (hit := await remembered_track(ref)) is not None:
        return hit
    if split_ref(ref)[0] not in STREAMING_CATALOGS:
        return None
    try:
        t = await svc.track(ref)
    except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:
        log.info("catalog track %s: %r", ref, e)
        async with session_scope() as s:
            own = await by_ref(s, ref)
            if not own or not own.artist or not own.title or own.title == ref:
                return None
            saved = own.catalog or {}
            source, ident = split_ref(ref)
            return CatalogTrack.model_validate({
                **saved, "ref": ref, "source": source, "id": ident,
                "title": own.title, "artist": own.artist, "album_title": own.album,
                "duration_s": own.duration_s, "isrc": own.isrc, "explicit": own.explicit,
            })
    await remember_track(t)
    return t
