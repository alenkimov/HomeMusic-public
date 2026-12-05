"""Durable, source-specific artist """

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime, timedelta

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import covers
from app.catalog import (
    artist_page,
    corrections,
    lookup,
    namesakes,
    registry,
    release_editions,
    release_records,
)
from app.catalog.asking import SourceProgress, SourceState, availability, tracked
from app.catalog.models import (
    ArtistPage,
    CatalogAlbum,
    CatalogArtist,
    numeric_id,
)
from app.catalog.schemas import DiscographyOut
from app.db import session_scope
from app.jobs.queue import enqueue, handler, notify
from app.library import artists
from app.library.owned import annotate_albums, annotate_tracks
from app.models import (
    Artist,
    ArtistCatalogRelease,
    ArtistRef,
    CatalogRelease,
    CatalogReleaseRef,
    Job,
    utcnow,
)
from app.services import svc
from app.tidy import editions

log = logging.getLogger(__name__)

JOB = "catalog_discography"
REFRESH = timedelta(days=1)
RETRY = timedelta(minutes=15)


async def artist_for(s: AsyncSession, ref: str) -> Artist | None:
    ident = numeric_id(ref)
    return await artists.by_id(s, ident) if ident is not None else await artists.by_ref(s, ref)


async def stored(s: AsyncSession, artist: Artist, *, with_tracks: bool = True) -> tuple[CatalogArtist, list[str], list[CatalogAlbum]]:
    profiles = list(await s.scalars(select(ArtistRef).where(ArtistRef.artist_id == artist.id)
                                    .order_by(ArtistRef.tied_at, ArtistRef.ref)))
    fallback = CatalogArtist(ref=f"artist:{artist.id}", id=str(artist.id), source="nd", name=artist.name)
    priority = {"sp": 0, "dz": 1, "ym": 2}
    for row in sorted(profiles, key=lambda r: priority.get(r.ref.partition(":")[0], 3)):
        if row.page_json:
            try:
                fallback = ArtistPage.model_validate(row.page_json).artist
            except ValidationError:
                continue
            break
    albums: dict[str, CatalogAlbum] = {}
    snapshot = CatalogReleaseRef.album_json if with_tracks else CatalogReleaseRef.album_json.op("-")("tracks")
    rows = await s.execute(
        select(ArtistCatalogRelease.profile_ref, CatalogReleaseRef.ref, snapshot)
        .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
        .join(ArtistRef, ArtistRef.ref == ArtistCatalogRelease.profile_ref)
        .where(ArtistRef.artist_id == artist.id, CatalogReleaseRef.album_json.is_not(None))
        .order_by(ArtistRef.tied_at, ArtistRef.ref, CatalogReleaseRef.ref)
    )
    for profile_ref, ref, snapshot in rows:
        if ref not in albums and ref not in namesakes.of(profile_ref):
            albums[ref] = CatalogAlbum.model_validate(snapshot)
    return (fallback.model_copy(update={"name": artist.name, "hub_artist_id": artist.id}),
            [row.ref for row in profiles], list(albums.values()))


async def observations(s: AsyncSession, artist_id: int) -> tuple[datetime | None, set[str]]:
    rows = (await s.execute(
        select(ArtistCatalogRelease.release_ref, func.max(ArtistCatalogRelease.seen_at),
               func.bool_or(ArtistCatalogRelease.listed))
        .join(ArtistRef, ArtistRef.ref == ArtistCatalogRelease.profile_ref)
        .where(ArtistRef.artist_id == artist_id)
        .group_by(ArtistCatalogRelease.release_ref)
    )).all()
    return max((seen for _, seen, _ in rows), default=None), {ref for ref, _, listed in rows if not listed}


def _snapshot(album: CatalogAlbum, previous: dict | None) -> dict:
    record = album.model_dump(mode="json")
    tracks = record["tracks"]
    expected = album.nb_tracks
    if previous and previous.get("tracks") and (not tracks or (expected and len(tracks) < expected)):
        record["tracks"] = previous["tracks"]
        record["nb_tracks"] = expected or previous.get("nb_tracks")
    for key in ("artist_ref", "cover_url", "cover_small_url", "release_date", "release_month", "original_release",
                "source_year", "year", "upc", "explicit", "genre", "nb_tracks"):
        if previous and record[key] is None:
            record[key] = previous.get(key)
    for key in ("artists", "artist_refs", "alternate_titles"):
        if previous and not record[key]:
            record[key] = previous.get(key, [])
    return record


def _matching_snapshot(snapshot: dict) -> dict:
    return {**{k: v for k, v in snapshot.items() if k not in {"tracks", "genre", "corrections"}},
            "tracks": [{k: v for k, v in track.items() if k not in {
                "preview_url", "rank", "spotify_plays", "cover_url", "cover_small_url", "corrections",
            }} for track in snapshot.get("tracks") or []]}


async def save(s: AsyncSession, albums: Iterable[CatalogAlbum], by_profile: dict[str, set[str]],
               complete: set[str], *, summary: bool = False) -> None:
    albums = {album.ref: album for album in albums}
    await registry.lock_editions(s)
    await corrections.observe_dates(s, albums.values())
    entries = {row.ref: row for row in await s.scalars(
        select(CatalogReleaseRef).where(CatalogReleaseRef.ref.in_(albums))
    )}
    previous = {ref: row.album_json for ref, row in entries.items() if row.album_json is not None}
    new = {ref: CatalogRelease(album_json=_snapshot(album, None))
           for ref, album in albums.items() if ref not in entries}
    s.add_all(new.values())
    await s.flush()
    for ref, album in albums.items():
        if entry := entries.get(ref):
            entry.album_json = _snapshot(album, entry.album_json)
        else:
            release = new[ref]
            entry = entries[ref] = CatalogReleaseRef(ref=ref, release_id=release.id, album_json=release.album_json)
            s.add(entry)
    # Keep the canonical fallback usable even when the first sighting only had a summary.
    by_id = {row.id: row for row in await s.scalars(select(CatalogRelease).where(
        CatalogRelease.id.in_({entry.release_id for entry in entries.values()})
    ))}
    aliases = set(await s.scalars(select(CatalogReleaseRef.release_id).where(
        CatalogReleaseRef.release_id.in_(by_id), ~CatalogReleaseRef.ref.startswith("lib:"),
    ).group_by(CatalogReleaseRef.release_id).having(func.count() > 1)))
    for entry in entries.values():
        root = by_id[entry.release_id]
        if root.album_json is None or (root.id not in aliases and root.album_json.get("ref") == entry.ref):
            root.album_json = _snapshot(albums[entry.ref], root.album_json)
    await s.flush()

    profiles = dict((await s.execute(select(ArtistRef.ref, ArtistRef.artist_id).where(ArtistRef.ref.in_(by_profile)))).all())
    known_memberships = set((await s.execute(select(ArtistCatalogRelease.profile_ref, ArtistCatalogRelease.release_ref)
                            .where(ArtistCatalogRelease.profile_ref.in_(profiles)))).all())
    changed = {ref for ref, entry in entries.items() if ref not in previous or
               _matching_snapshot(previous[ref]) != _matching_snapshot(entry.album_json)}
    now = utcnow()
    memberships = []
    by_artist: dict[int, editions.ReleaseChanges] = {}
    for profile, artist_id in profiles.items():
        refs = by_profile[profile] & albums.keys()
        memberships.extend({"profile_ref": profile, "release_ref": ref, "seen_at": now, "listed": True} for ref in refs)
        for ref in refs:
            if ref in changed or (profile, ref) not in known_memberships:
                scope = by_artist.setdefault(artist_id, editions.ReleaseChanges())
                scope.include(CatalogAlbum.model_validate(entries[ref].album_json))
                if ref in previous:
                    scope.include(CatalogAlbum.model_validate(previous[ref]))
        if profile in complete:
            await s.execute(update(ArtistCatalogRelease).where(
                ArtistCatalogRelease.profile_ref == profile, ArtistCatalogRelease.release_ref.not_in(refs),
            ).values(listed=False))
    if memberships:
        stmt = insert(ArtistCatalogRelease)
        key = [ArtistCatalogRelease.profile_ref, ArtistCatalogRelease.release_ref]
        upsert = stmt.on_conflict_do_nothing(index_elements=key) if summary else stmt.on_conflict_do_update(
            index_elements=key, set_={"seen_at": stmt.excluded.seen_at, "listed": stmt.excluded.listed},
        )
        await s.execute(upsert, memberships)
    for artist_id, scope in sorted(by_artist.items()):
        await editions.request(s, artist_id, scope)


async def request(s: AsyncSession, artist_id: int) -> bool:
    await s.execute(select(func.pg_advisory_xact_lock(7013437, artist_id)))
    packed = await s.get_one(Artist, artist_id, populate_existing=True)
    if packed.discography_refresh_after and packed.discography_refresh_after > utcnow():
        return False
    if await s.scalar(select(Job.id).where(
        Job.kind == JOB, Job.status.in_(("queued", "running")),
        Job.payload_json["artist_id"].as_integer() == artist_id,
    ).limit(1)) is not None:
        return True
    await enqueue(s, JOB, {"artist_id": artist_id}, priority=-3, max_attempts=1)
    return True


async def warm_covers(albums: Iterable[CatalogAlbum]) -> None:
    urls = dict.fromkeys(url for album in albums for url in (album.cover_url, album.cover_small_url)
                         if url and covers.allowed(url))
    gate = asyncio.Semaphore(4)

    async def keep(url: str) -> None:
        async with gate:
            await covers.fetch_cover(url)

    await asyncio.gather(*(keep(url) for url in urls), return_exceptions=True)


@handler(JOB)
async def refresh(job: Job) -> None:
    from app.events import bus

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
            except Exception as e:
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
        if a.tracks is not None:
            return a
        async def fetch() -> CatalogAlbum:
            async with gate:
                album = await release_records.get_album(a.ref)
                if a.nb_tracks and (not album.nb_tracks or album.nb_tracks < a.nb_tracks):
                    return album.model_copy(update={"nb_tracks": a.nb_tracks})
                return album

        try:
            return await tracked(progress, a.source, fetch())
        except Exception as e:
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
        failed = (partial or any(lookup.source_available(r) and r not in observed and r not in complete for r in records)
                  or any(a.tracks is None for a in detailed))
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
