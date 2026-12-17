"""An artist's discography as their page shows it: the catalogs asked anew (a job of the queue, and at once when
it is opened), what is kept shown meanwhile, the editions of a release as one."""

from __future__ import annotations

import asyncio
import logging

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import (
    artist_page,
    lookup,
    namesakes,
    release_editions,
    release_records,
)
from app.catalog.asking import SourceProgress, SourceState, availability, tracked
from app.catalog.discographies import JOB, REFRESH, RETRY, artist_for, observations, request, save, stored, warm_covers
from app.catalog.models import (
    CatalogAlbum,
    CatalogArtist,
    CatalogNotFound,
)
from app.catalog.schemas import DiscographyOut
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.jobs.queue import handler, notify
from app.library import artists
from app.library.owned import annotate_albums, annotate_tracks
from app.models.artists import Artist
from app.models.base import utcnow
from app.models.system import Job
from app.services import svc

log = logging.getLogger(__name__)


@handler(JOB)
async def refresh(job: Job) -> None:
    artist_id = job.payload_json["artist_id"]
    async with session_scope() as s:
        artist = await artists.by_id(s, artist_id)
        if artist is None or artist.id != artist_id:
            return
    try:
        async with session_scope() as s:
            profile, refs, albums, *_ = await refresh_discography(s, str(artist_id), wait=True)
        bus.broadcast("artist", {"id": profile.hub_artist_id, "refs": refs})
        await warm_covers(albums)
    except Exception:
        async with session_scope() as s:
            await s.execute(update(Artist).where(Artist.id == artist_id).values(discography_refresh_after=utcnow() + RETRY))
        bus.broadcast("artist", {"id": artist_id, "refs": []})
        raise


DISCOGRAPHY_PARALLEL = 4  # releases asked of the catalog at once (each is kept by the catalog's own cache after)


def _spotify_discography_state(result: tuple[list[CatalogAlbum], bool, bool]) -> SourceState:
    albums, partial, pending = result
    if pending:
        return "searching"
    return "error" if partial else availability(albums)


async def discography_page(s: AsyncSession, ref: str, user_id: int, progress: SourceProgress | None = None) -> DiscographyOut:
    artist = await artist_for(s, ref)
    if artist:
        profile, records, albums = await stored(s, artist)
        if albums:
            refreshing = await request(s, artist.id)
            await s.commit()
            if refreshing:
                notify()
            return await show_discography(s, profile, records, albums, user_id, refreshing=refreshing)
    profile, records, albums, partial, pending = await refresh_discography(s, ref, progress=progress)
    refreshing = bool(records and await request(s, profile.hub_artist_id))
    await s.commit()
    if refreshing:
        notify()
    return await show_discography(s, profile, records, albums, user_id, partial=partial, pending=pending,
                                   refreshing=refreshing)


async def refresh_discography(
    s: AsyncSession, ref: str, progress: SourceProgress | None = None, *, wait: bool = False,
) -> tuple[CatalogArtist, list[str], list[CatalogAlbum], bool, bool]:
    observed: set[str] = set()
    profile, records, _, pages = await artist_page.whole_artist(s, ref, include_sources=False, progress=progress, observed=observed)
    by_profile = {page.artist.ref: {a.ref for a in page.albums} for page in pages if page.artist.ref in observed}
    by_ref = {a.ref: a for page in pages for a in page.albums}
    complete: set[str] = set()
    partial = pending = False
    if svc.spotify is not None:
        for spotify_ref in (r for r in records if r.startswith("sp:")):
            try:
                releases, incomplete, in_progress = await tracked(
                    progress, "sp", (svc.spotify.discography(spotify_ref.partition(":")[2], wait=True)
                                     if wait else svc.spotify.discography(spotify_ref.partition(":")[2])),
                    _spotify_discography_state,
                )
            except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:
                log.info("discography of %s: Spotify releases unavailable: %r", ref, e)
                partial = True
                continue
            partial |= incomplete
            pending |= in_progress
            if not (incomplete or in_progress):
                by_profile[spotify_ref] = {a.ref for a in releases}
                complete.add(spotify_ref)
            else:
                by_profile.setdefault(spotify_ref, set()).update(a.ref for a in releases)
            by_ref.update((a.ref, a) for a in releases)
    gate = asyncio.Semaphore(DISCOGRAPHY_PARALLEL)

    async def whole(a: CatalogAlbum) -> CatalogAlbum:
        # MusicBrainz is rate-limited to 1 req/s: keep release-group summary cards here and fetch full tracklists lazily on open.
        if a.tracks is not None or a.source == "mb":
            return a
        async def fetch() -> CatalogAlbum:
            async with gate:
                album = await release_records.get_album(a.ref)
                if a.nb_tracks and (not album.nb_tracks or album.nb_tracks < a.nb_tracks):
                    return album.model_copy(update={"nb_tracks": a.nb_tracks})
                return album

        try:
            return await tracked(progress, a.source, fetch())
        except (HTTPException, CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:
            log.info("discography of %s: no tracks of %s: %r", ref, a.ref, e)
            return a

    artist = await s.get_one(Artist, profile.hub_artist_id)
    _, _, kept = await stored(s, artist)
    seen_now = set().union(*by_profile.values())
    for record in kept:
        if ((not wait or record.ref not in seen_now) and (fresh := by_ref.get(record.ref))
                and fresh.tracks is None and record.tracks is not None
                and (fresh.nb_tracks is None or fresh.nb_tracks == len(record.tracks))):
            by_ref[record.ref] = fresh.model_copy(update={"tracks": record.tracks})
    detailed = list(await asyncio.gather(*(whole(a) for a in by_ref.values())))
    await save(s, detailed, by_profile, complete)
    if wait:
        has_clean = any(r.startswith(("sp:", "am:", "ym:", "mb:")) for r in records)
        failed = (
            partial
            or any(
                lookup.source_available(r)
                and not (has_clean and r.startswith("dz:"))
                and r not in observed
                and r not in complete
                for r in records
            )
            or any(a.tracks is None and a.source != "mb" for a in detailed)
        )
        artist.discography_refresh_after = utcnow() + (RETRY if failed else REFRESH)
    await s.commit()
    notify()
    profile, records, albums = await stored(s, artist)
    return profile, records, albums, partial, pending


async def show_discography(
    s: AsyncSession, profile: CatalogArtist, records: list[str], releases: list[CatalogAlbum],
    user_id: int, *, partial: bool = False, pending: bool = False, refreshing: bool = False,
) -> DiscographyOut:
    groups = await artist_page.artist_albums(s, releases, discover=False)
    observed_at, unlisted = await observations(s, profile.hub_artist_id)
    albums = [group[0] for group in groups.values()]
    # ownership of every track in one go, then back to its release
    flat = [t for a in albums for t in (a.tracks or [])]
    told = iter(await annotate_tracks(s, flat, user_id))
    outs = await annotate_albums(s, [a.model_copy(update={"tracks": None}) for a in albums], user_id)
    for o, a, group in zip(outs, albums, groups.values(), strict=True):
        o.found_in = release_records.album_sources(group)
        o.catalog_unlisted = all(record.ref in unlisted for record in group)
        if a.tracks is not None:
            o.tracks = [next(told) for _ in a.tracks]
            owned = sum(1 for t in o.tracks if t.owned)
            o.owned_count = owned
            o.owned_status = "full" if owned and owned >= len(o.tracks) else ("partial" if owned else "none")
    represented = {a.library_album_id for a in outs}
    local = [a for a in await artist_page.library_artist_albums(s, profile.hub_artist_id, with_tracks=True)
             if int(a.id) not in represented]
    outs.extend(await annotate_albums(s, local, user_id))
    outs = await release_editions.collapse_editions(s, outs, user_id)
    outs.sort(key=lambda a: (a.release_date.year if a.release_date else a.year or 0,
                             a.release_date.month if a.release_date else 0,
                             a.release_date.day if a.release_date else 0), reverse=True)
    return DiscographyOut(artist=profile, albums=outs, excluded=sum(len(namesakes.of(r)) for r in records),
                          profiles=records, spotify_partial=partial, spotify_pending=pending, refreshing=refreshing,
                          observed_at=observed_at)
