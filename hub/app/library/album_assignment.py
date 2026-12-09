"""Manual album membership and artwork suggestions for library tracks."""

from __future__ import annotations

import asyncio
import logging

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.catalog import release_links, release_matches
from app.catalog.identity import recording_evidence
from app.catalog.models import CatalogAlbum
from app.library import access, covers_kept, editor, tagger
from app.library import artists as artists_
from app.library.artwork import album_cover_url
from app.library.importer import album_reldir
from app.library.layout import library_abs, lock_library
from app.library.tracks import catalog_bound
from app.matching.normalize import normalize_title
from app.models.accounts import User
from app.models.artists import ArtistRef, TrackArtist
from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef
from app.models.library import Album, CoverVariant, LibraryEvent, Track

log = logging.getLogger(__name__)
CATALOG_ALBUM_FIXED = "Альбом каталожного трека определяется каталогом"


async def can_assign(s: AsyncSession, user: User, track: Track) -> bool:
    return access.owns_track(user, track) and not await catalog_bound(s, track)


async def check_tracks(s: AsyncSession, user: User, ids: list[int]) -> list[Track]:
    await lock_library(s)
    rows = (await s.scalars(select(Track).where(Track.id.in_(ids)).order_by(Track.id)
                            .with_for_update(of=Track).execution_options(populate_existing=True))).all()
    if len(rows) != len(set(ids)) or any(not access.owns_track(user, track) for track in rows):
        raise HTTPException(404, "Трек не найден")
    for track in rows:
        if not await can_assign(s, user, track):
            raise HTTPException(409, CATALOG_ALBUM_FIXED)
    return list(rows)


async def _track_picture(s: AsyncSession, track: Track) -> bytes | None:
    if own := await covers_kept.track_cover(s, track.id):
        return own
    if track.path:
        try:
            return await asyncio.to_thread(tagger.read_cover, library_abs(track.path))
        except (OSError, ValueError) as e:
            log.debug("album_assignment: cover unreadable for track %s: %r", track.id, e)
    return None


async def assign(s: AsyncSession, user: User, tracks: list[Track], target: Album | None) -> None:
    cover = await editor._album_cover(target) if target else None
    for track in tracks:
        before = track.album_id
        if before == (target.id if target else None):
            continue
        if not target and not track.cover_key and (image := await _track_picture(s, track)):
            try:
                prepared = await asyncio.to_thread(tagger.prepare_cover, image)
            except ValueError as e:
                log.debug("album_assignment: cover prepare failed for track %s: %r", track.id, e)
            else:
                await covers_kept.keep_track_cover(s, track, image, prepared, {"source": "file"}, user.id)
        track.track_no = track.disc_no = None
        await editor.relocate_track(s, track, target, cover=cover, clean_source=before is None)
        audit.record_edit(s, "track", track.id, {"album_id": [before, track.album_id]}, user_id=user.id,
                          meta={"album_title": target.title if target else None})
    await s.flush()


async def _pixels(data: bytes | None) -> bytes | None:
    if data:
        try:
            return await asyncio.to_thread(release_matches.pixels, data)
        except (OSError, ValueError) as e:
            log.debug("album_assignment: cover pixels failed: %r", e)
    return None


async def suggestions(s: AsyncSession, user: User, track: Track, query: str | None) -> list[dict]:
    picture = await _pixels(await _track_picture(s, track))
    words = normalize_title(query).text.split() if query else []

    original_album = LibraryEvent.meta_json["file"]["original_album"].as_string()
    hint = normalize_title(await s.scalar(select(original_album).where(
        LibraryEvent.entity_type == "track",
        LibraryEvent.entity_id == track.id,
        LibraryEvent.category == "file",
        original_album.is_not(None),
    ).order_by(LibraryEvent.id.desc()).limit(1))).text
    local = list(await s.scalars(select(Album).where(access.albums_of(user)).order_by(Album.updated_at.desc())))
    local = [a for a in local if a.id != track.album_id and (
        not words or all(w in normalize_title(f"{a.title} {a.album_artist}").text for w in words))]
    people = await artists_.reader(s, [track.artist, *(a.album_artist for a in local)])
    artist = people.who(track.artist)
    local.sort(key=lambda a: (people.who(a.album_artist) != artist, normalize_title(a.title).text != hint))
    local = local[:180 if picture else 45]
    saved_covers = dict((await s.execute(select(CoverVariant.subject_id, CoverVariant.pixels).where(
        CoverVariant.subject_type == "album", CoverVariant.main, CoverVariant.subject_id.in_([a.id for a in local]),
    ))).all()) if picture and local else {}
    permits = asyncio.Semaphore(8)

    async def local_choice(album: Album) -> dict:
        small = saved_covers.get(album.id)
        if picture and not small and album.cover_path:
            async with permits:
                try:
                    image = await asyncio.to_thread((library_abs(album_reldir(album)) / "cover.jpg").read_bytes)
                except OSError:
                    image = None
                small = await _pixels(image)
        return {"album_id": album.id, "title": album.title, "artist": album.album_artist, "year": album.year,
                "cover_url": album_cover_url(album), "cover_match": release_matches.same_picture(picture, small)}

    profiles = select(ArtistRef.ref).join(TrackArtist, TrackArtist.artist_id == ArtistRef.artist_id).where(
        TrackArtist.track_id == track.id,
    )
    saved = (await s.scalars(select(CatalogRelease)
            .join(CatalogReleaseRef).join(ArtistCatalogRelease, ArtistCatalogRelease.release_ref == CatalogReleaseRef.ref)
            .where(ArtistCatalogRelease.profile_ref.in_(profiles), ArtistCatalogRelease.listed,
                   CatalogRelease.album_id.is_(None), CatalogRelease.merged_into_id.is_(None),
                   CatalogRelease.edition_of_id.is_(None), CatalogRelease.album_json.is_not(None))
            .distinct().order_by(CatalogRelease.id.desc()).limit(100))).all()
    snapshots = [(row.id, release_links.edition_snapshot(row)) for row in saved]
    if words:
        snapshots = [(i, a) for i, a in snapshots if all(w in normalize_title(f"{a.title} {a.artist}").text for w in words)]

    async def catalog_choice(ident: int, album: CatalogAlbum, fetch: bool) -> dict:
        listed = any(e.same_recording or (e.same_names and not e.conflicts and e.duration_delta is not None)
                     for t in album.tracks or [] if (e := recording_evidence(track, t)))
        small = None
        if picture:
            async with permits:
                try:
                    small = await release_matches.kept_cover(album)
                    if not small and fetch:
                        async with asyncio.timeout(4):
                            small = await release_matches.cover_of(album)
                except (OSError, ValueError, TimeoutError) as e:
                    log.debug("album_assignment: release cover unavailable for %s: %r", album.ref, e)
        return {"release_id": ident, "title": album.title, "artist": album.artist, "year": album.year,
                "cover_url": album.cover_small_url or album.cover_url, "in_tracklist": listed,
                "cover_match": release_matches.same_picture(picture, small)}

    found = await asyncio.gather(*(local_choice(a) for a in local), *(
        catalog_choice(i, a, not words and n < 8) for n, (i, a) in enumerate(snapshots)
    ))
    people = await artists_.reader(s, [a["artist"] for a in found])
    found.sort(key=lambda a: (not a["cover_match"], not a.get("in_tracklist", False),
                              normalize_title(a["title"]).text != hint, people.who(a["artist"]) != artist,
                              not a.get("album_id")))
    return found[:30]
