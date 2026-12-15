"""All playable, deduplicated tracks of an artist's discography (albums, singles, and EPs — no compilations).

Used by artist shuffle playback so shuffling an artist draws from their full available catalog rather than only
the top-10 popular tracks, while staying instant on cached discographies and non-blocking on first-ever visits.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from urllib.parse import quote

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import artist_page, discographies, registry, release_editions
from app.catalog.models import ArtistPage, CatalogTrack
from app.catalog.schemas import AlbumOut, ArtistTracksOut, TrackOut
from app.jobs.queue import notify
from app.library import versions
from app.library.owned import annotate_albums, annotate_tracks
from app.matching.normalize import clean_isrc, normalize_title, version_signature
from app.models.artists import ArtistRef, TrackArtist
from app.models.library import Track, TrackFile

log = logging.getLogger(__name__)
_KIND_RANK: dict[str, int] = {"album": 0, "ep": 1, "single": 2}


def _release_sort_key(album: AlbumOut) -> tuple[int, int, int, int]:
    rank = _KIND_RANK.get(album.record_type or "album", 0)
    rd = album.release_date
    y = rd.year if rd else (album.year or 9999)
    m = rd.month if rd else 12
    d = rd.day if rd else 31
    return (rank, y, m, d)


def _is_playable(track: TrackOut) -> bool:
    return bool(track.owned) or not (track.unknown or track.unavailable)


def _title_dedupe_key(title: str) -> tuple[str, tuple[str | None, str]]:
    norm = normalize_title(title)
    base = norm.latin or title.strip().casefold()
    return (base, version_signature(norm.version))


def dedupe_discography_tracks(
    albums: Sequence[AlbumOut],
    extra: Sequence[TrackOut] = (),
) -> list[TrackOut]:
    """Flatten albums/singles/EPs (skipping compilations) into a deduplicated list of playable tracks.

    Album cuts win over singles/EPs, earlier releases win over reissues, and owned library tracks upgrade
    unowned catalog duplicates when both exist for the same recording.
    """
    non_compiles = [a for a in albums if a.record_type != "compile"]
    ordered_albums = sorted(non_compiles, key=_release_sort_key)

    kept: list[TrackOut] = []
    by_ref: dict[str, int] = {}
    by_lib: dict[int, int] = {}
    by_isrc: dict[str, int] = {}
    by_title: dict[tuple[str, tuple[str | None, str]], int] = {}

    def register(idx: int, track: TrackOut) -> None:
        by_ref[track.ref] = idx
        if track.library_track_id is not None:
            by_lib[track.library_track_id] = idx
        if isrc := clean_isrc(track.isrc):
            by_isrc[isrc] = idx
        by_title[_title_dedupe_key(track.title)] = idx

    def accept(track: TrackOut, fallback_cover: tuple[str | None, str | None] = (None, None)) -> None:
        if not _is_playable(track):
            return
        if not track.cover_url and not track.cover_small_url and (fallback_cover[0] or fallback_cover[1]):
            track = track.model_copy(update={
                "cover_url": fallback_cover[0] or fallback_cover[1],
                "cover_small_url": fallback_cover[1] or fallback_cover[0],
            })
        isrc = clean_isrc(track.isrc)
        tkey = _title_dedupe_key(track.title)
        hit = by_ref.get(track.ref)
        if hit is None and track.library_track_id is not None:
            hit = by_lib.get(track.library_track_id)
        if hit is None and isrc is not None:
            hit = by_isrc.get(isrc)
        if hit is None:
            hit = by_title.get(tkey)
        if hit is not None:
            if not kept[hit].owned and track.owned:
                kept[hit] = track
                register(hit, track)
            return
        idx = len(kept)
        kept.append(track)
        register(idx, track)

    for album in ordered_albums:
        cover = (album.cover_url, album.cover_small_url)
        for track in album.tracks or ():
            accept(track, cover)
    for track in extra:
        accept(track)
    return kept


async def _cached_top_tracks(s: AsyncSession, artist_id: int) -> list[CatalogTrack]:
    rows = list(await s.scalars(select(ArtistRef.page_json).where(
        ArtistRef.artist_id == artist_id, ArtistRef.page_json.is_not(None),
    )))
    out: list[CatalogTrack] = []
    for raw in rows:
        try:
            page = ArtistPage.model_validate(raw)
        except ValidationError as e:
            log.debug("artist_tracks: stale page_json for artist %s: %r", artist_id, e)
            continue
        out.extend(page.top_tracks)
    return out


async def artist_tracks(s: AsyncSession, ref: str, user_id: int) -> ArtistTracksOut:
    """Return every available deduplicated track for an artist from stored discography + library.

    Never blocks on slow external catalog scraping: if full album tracklists are not yet cached in the DB,
    returns immediately with what is already known (`complete=False`) and enqueues the background
    `catalog_discography` refresh job so the player can merge the rest seamlessly when ready.
    """
    artist = await discographies.artist_for(s, ref)
    if artist is None:
        return ArtistTracksOut(artist_id=None, tracks=[], complete=True, refreshing=False)

    _, _, stored = await discographies.stored(s, artist, with_tracks=True)
    non_compile_stored = [a for a in stored if a.record_type != "compile"]
    missing_tracks = any(a.tracks is None for a in non_compile_stored)
    has_catalog_tracks = any(a.tracks for a in non_compile_stored)

    groups = await artist_page.artist_albums(s, non_compile_stored, discover=False) if non_compile_stored else {}
    albums = [group[0] for group in groups.values()]
    flat = [t for a in albums for t in (a.tracks or [])]
    told = iter(await annotate_tracks(s, flat, user_id)) if flat else iter(())
    outs = await annotate_albums(s, [a.model_copy(update={"tracks": None}) for a in albums], user_id) if albums else []
    for out, album in zip(outs, albums, strict=True):
        if album.tracks is not None:
            out.tracks = [next(told) for _ in album.tracks]

    represented = {a.library_album_id for a in outs if a.library_album_id is not None}
    local_albums = [
        a for a in await artist_page.library_artist_albums(s, artist.id, with_tracks=True)
        if int(a.id) not in represented
    ]
    if local_albums:
        outs.extend(await annotate_albums(s, local_albums, user_id))
    if outs:
        outs = await release_editions.collapse_editions(s, outs, user_id)

    # Include any standalone library tracks credited to this artist (e.g. singles/loosies without album rows).
    local_rows = list(await s.scalars(
        select(Track)
        .join(TrackArtist, TrackArtist.track_id == Track.id)
        .join(TrackFile, TrackFile.track_id == Track.id)
        .where(TrackArtist.artist_id == artist.id, TrackFile.main.is_(True))
        .order_by(Track.id.desc())
    ))
    extra_catalog: list[CatalogTrack] = [registry.library_track(t) for t in local_rows]
    if missing_tracks or not has_catalog_tracks:
        extra_catalog.extend(await _cached_top_tracks(s, artist.id))
    extra = await annotate_tracks(s, extra_catalog, user_id) if extra_catalog else []

    tracks = dedupe_discography_tracks(outs, extra)
    if tracks:
        tracks = await versions.once(s, tracks, lambda t: t.library_track_id)
        album_art = {a.ref: a for a in outs if a.cover_url or a.cover_small_url}
        for track in tracks:
            if track.cover_url or track.cover_small_url:
                continue
            if album := album_art.get(track.album_ref or ""):
                track.cover_url, track.cover_small_url = album.cover_url, album.cover_small_url
            elif track.source in artist_page.COVER_CATALOGS:
                track.cover_url = track.cover_small_url = f"/api/catalog/track/{quote(track.ref, safe='')}/cover"

    refreshing = await discographies.request(s, artist.id)
    await s.commit()
    if refreshing:
        notify()
    complete = bool(non_compile_stored) and not missing_tracks
    if not non_compile_stored and local_rows and not refreshing:
        complete = True
    return ArtistTracksOut(artist_id=artist.id, tracks=tracks, complete=complete, refreshing=refreshing)
