"""What a download looks for: the catalog's word of a track (its meta: names, album, date, cover), and the query
the sources are asked with."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from fastapi import HTTPException

from app.catalog import corrections, lookup
from app.catalog.merged_records import combined_track
from app.catalog.models import CatalogAlbum, CatalogNotFound, CatalogTrack, split_ref
from app.catalog.release_records import release_record
from app.catalog.track_records import remembered_track
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.jobs.queue import PermanentError
from app.providers.base import TrackQuery
from app.services import svc
from app.tags import RELEASE_GENRE_SOURCES

log = logging.getLogger(__name__)


def meta_from_catalog(t: CatalogTrack, album: CatalogAlbum | None = None) -> dict[str, Any]:
    m: dict[str, Any] = {
        "track_ref": t.ref,
        "album_ref": album.ref if album is not None else t.album_ref,
        "artists": t.artists or [t.artist],
        "artist_refs": (t.artist_refs if t.artists else [t.artist_ref]) or [],
        "album": t.album_title,
        "album_artist": t.album_artist,
        "track_no": t.track_no,
        "disc_no": t.disc_no,
        "isrc": t.isrc,
        "explicit": t.explicit,
        "release_date": t.release_date.isoformat() if t.release_date else None,
        "cover_url": t.cover_url,
        "duration_s": t.duration_s,
        "spotify_id": t.spotify_id,
        "spotify_plays": t.spotify_plays,
    }
    if t.source == "dz":
        m["deezer_track_id"] = t.id
        if t.album_ref:
            m["deezer_album_id"] = split_ref(t.album_ref)[1]
    if album is not None:
        m.update(
            album=album.title,
            album_artist=album.artist,
            album_artists=album.artists or None,
            record_type=album.record_type,
            release_date=album.release_date.isoformat() if album.release_date else m.get("release_date"),
            year=album.year,
            cover_url=album.cover_url or m.get("cover_url"),
            genre=album.genre,
            genre_source=RELEASE_GENRE_SOURCES.get(album.source) if album.genre else None,
            upc=album.upc,
            track_total=album.nb_tracks or (len(album.tracks) if album.tracks else None),
        )
        if album.source == "dz":
            m["deezer_album_id"] = album.id
    return {k: v for k, v in m.items() if v is not None}


async def complete_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """Fill album details (track number, cover, release type...) for a Deezer track known only by id."""
    if not meta.get("deezer_track_id") or (meta.get("track_no") and meta.get("record_type")) or svc.deezer is None:
        return meta
    try:
        t = await svc.deezer.get_track(meta["deezer_track_id"])
        album = await svc.deezer.get_album(split_ref(t.album_ref)[1]) if t.album_ref else None
    except (CatalogNotFound, *EXTERNAL_ERRORS) as e:
        log.warning("deezer meta for %s failed: %r", meta.get("deezer_track_id"), e)
        return meta
    if album and album.tracks:
        hit = next((x for x in album.tracks if x.id == t.id), None)
        if hit:
            t = t.model_copy(update={"track_no": hit.track_no or t.track_no, "disc_no": hit.disc_no or t.disc_no})

    if saved := await remembered_track(t.ref):
        t = combined_track([t, saved])
    merged = meta_from_catalog(t, album)
    # who the track is by is the catalog's word of this very track — the names and, beside each, its record: the
    # caller's own list of names (a service's, a search's with the first artist only) would stand beside the records
    # of others
    merged.update({k: v for k, v in meta.items()
                   if v is not None and k not in ("track_no", "disc_no", "artists", "artist_refs")})
    for k in ("track_no", "disc_no"):
        merged[k] = merged.get(k) or meta.get(k)
    return merged


async def resolve_catalog_meta(q: TrackQuery) -> dict[str, Any] | None:
    """Find a confident catalog match for the downloaded file's metadata."""
    t = await resolve_catalog_track(q)
    return meta_from_catalog(t) if t else None


async def resolve_catalog_track(q: TrackQuery) -> CatalogTrack | None:
    try:
        match = await lookup.match_track(q)
    except lookup.CatalogUnavailable:
        log.info("no catalog available to identify %r", q.title)
        return None
    return match.track if match is not None and match.verdict == "auto" else None


def parse_date(v: Any) -> date | None:
    if not v:
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def query_from_track(t: CatalogTrack) -> TrackQuery:
    audio_ref = t.verified_audio_ref or t.ref
    return TrackQuery(artist=t.artist, title=t.title, album=t.album_title, duration_s=t.duration_s, isrc=t.isrc,
                      explicit=t.explicit, yandex_id=audio_ref[3:] if audio_ref.startswith("ym:") else None)


async def get_catalog_album(ref: str) -> CatalogAlbum:
    try:
        async with session_scope() as s:
            album, _, _, _ = await release_record(s, ref, credited=False)
            return (await corrections.albums(s, [album]))[0]
    except HTTPException as error:
        if error.status_code == 404:
            raise CatalogNotFound(ref) from error
        if error.status_code == 400:
            raise PermanentError(str(error.detail)) from error
        raise
