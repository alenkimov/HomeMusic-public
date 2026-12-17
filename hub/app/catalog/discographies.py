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
    corrections,
    namesakes,
    registry,
)
from app.catalog.models import (
    ArtistPage,
    CatalogAlbum,
    CatalogArtist,
    numeric_id,
)
from app.catalog.registry import kept_snapshot
from app.jobs.queue import enqueue
from app.library import artists
from app.models.artists import Artist, ArtistRef
from app.models.base import utcnow
from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseMatch, CatalogReleaseRef
from app.models.system import Job
from app.tidy import edition_recheck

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
    priority = {"sp": 0, "am": 1, "ym": 2, "mb": 3, "dz": 4}
    has_clean_catalog = any(r.ref.startswith(("sp:", "am:", "ym:", "mb:")) for r in profiles)
    for row in sorted(profiles, key=lambda r: priority.get(r.ref.partition(":")[0], 4)):
        if has_clean_catalog and row.ref.startswith("dz:"):
            continue
        if row.page_json:
            try:
                fallback = ArtistPage.model_validate(row.page_json).artist
            except ValidationError as e:
                log.debug("discographies: stale page_json for %s: %r", row.ref, e)
                continue
            break
    albums: dict[str, CatalogAlbum] = {}
    snapshot = CatalogReleaseRef.album_json if with_tracks else CatalogReleaseRef.album_json.op("-")("tracks")
    parent_col = CatalogRelease.album_json if with_tracks else CatalogRelease.album_json.op("-")("tracks")
    rows = await s.execute(
        select(
            ArtistCatalogRelease.profile_ref,
            CatalogReleaseRef.ref,
            snapshot,
            CatalogReleaseRef.has_tracks,
            parent_col,
        )
        .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
        .join(CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id)
        .join(ArtistRef, ArtistRef.ref == ArtistCatalogRelease.profile_ref)
        .where(ArtistRef.artist_id == artist.id, CatalogReleaseRef.album_json.is_not(None))
        .order_by(ArtistRef.tied_at, ArtistRef.ref, CatalogReleaseRef.ref)
    )
    for profile_ref, ref, snap, has_tracks, parent_snap in rows:
        # Deezer is demoted from discographies once the artist has at least one clean catalog profile
        if has_clean_catalog and profile_ref.startswith("dz:"):
            continue
        if ref not in albums and ref not in namesakes.of(profile_ref):
            parsed = CatalogAlbum.model_validate(snap)
            if (
                not has_tracks
                and isinstance(parent_snap, dict)
                and parent_snap.get("ref") == ref
            ):
                parsed = CatalogAlbum.model_validate(kept_snapshot(parsed, parent_snap))
            albums[ref] = parsed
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


def _matching_snapshot(snapshot: dict) -> dict:
    return {**{k: v for k, v in snapshot.items() if k not in {"tracks", "genre", "corrections"}},
            "tracks": [{k: v for k, v in track.items() if k not in {
                "preview_url", "rank", "spotify_plays", "cover_url", "cover_small_url", "corrections",
            }} for track in snapshot.get("tracks") or []]}


async def save(s: AsyncSession, albums: Iterable[CatalogAlbum], by_profile: dict[str, set[str]],
               complete: set[str], *, summary: bool = False) -> None:
    by_ref: dict[str, CatalogAlbum] = {album.ref: album for album in albums}
    await registry.lock_editions(s)
    await corrections.observe_dates(s, by_ref.values())
    entries = {row.ref: row for row in await s.scalars(
        select(CatalogReleaseRef).where(CatalogReleaseRef.ref.in_(by_ref))
    )}
    previous = {ref: row.album_json for ref, row in entries.items() if row.album_json is not None}
    missing_refs = [ref for ref in by_ref if ref not in entries]
    # Reuse existing CatalogRelease roots for refs that already belong to a confirmed CatalogReleaseMatch group.
    matched_release_id: dict[str, int] = {}
    if missing_refs:
        group_by_ref = dict((await s.execute(
            select(CatalogReleaseMatch.ref, CatalogReleaseMatch.group_ref)
            .where(CatalogReleaseMatch.ref.in_(missing_refs))
        )).all())
        if group_by_ref:
            peer_rows = (await s.execute(
                select(CatalogReleaseMatch.group_ref, CatalogReleaseRef.release_id)
                .join(CatalogReleaseRef, CatalogReleaseRef.ref == CatalogReleaseMatch.ref)
                .join(CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id)
                .where(
                    CatalogReleaseMatch.group_ref.in_(set(group_by_ref.values())),
                    CatalogRelease.merged_into_id.is_(None),
                )
                .order_by(CatalogRelease.id)
            )).all()
            release_by_group: dict[str, int] = {}
            for gref, rid in peer_rows:
                release_by_group.setdefault(gref, rid)
            for ref, gref in group_by_ref.items():
                if gref in release_by_group:
                    matched_release_id[ref] = release_by_group[gref]
        # Also collapse multiple missing refs from the same match group onto a single new CatalogRelease.
        new_by_group: dict[str, CatalogRelease] = {}
        new: dict[str, CatalogRelease] = {}
        for ref in missing_refs:
            if ref in matched_release_id:
                continue
            gref = group_by_ref.get(ref)
            if gref and gref in new_by_group:
                new[ref] = new_by_group[gref]
            else:
                rel = CatalogRelease(album_json=kept_snapshot(by_ref[ref], None))
                new[ref] = rel
                if gref:
                    new_by_group[gref] = rel
                s.add(rel)
    else:
        new = {}
    await s.flush()
    for ref, album in by_ref.items():
        if entry := entries.get(ref):
            entry.album_json = kept_snapshot(album, entry.album_json)
        elif ref in matched_release_id:
            entry = entries[ref] = CatalogReleaseRef(
                ref=ref, release_id=matched_release_id[ref], album_json=kept_snapshot(album, None),
            )
            s.add(entry)
        else:
            release = new[ref]
            entry = entries[ref] = CatalogReleaseRef(
                ref=ref, release_id=release.id, album_json=kept_snapshot(album, None),
            )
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
            root.album_json = kept_snapshot(by_ref[entry.ref], root.album_json)
    await s.flush()

    profiles = dict((await s.execute(select(ArtistRef.ref, ArtistRef.artist_id).where(ArtistRef.ref.in_(by_profile)))).all())
    known_memberships = set((await s.execute(select(ArtistCatalogRelease.profile_ref, ArtistCatalogRelease.release_ref)
                            .where(ArtistCatalogRelease.profile_ref.in_(profiles)))).all())
    changed = {ref for ref, entry in entries.items() if ref not in previous or
               _matching_snapshot(previous[ref]) != _matching_snapshot(entry.album_json)}
    now = utcnow()
    memberships = []
    by_artist: dict[int, edition_recheck.ReleaseChanges] = {}
    for profile, artist_id in profiles.items():
        refs = by_profile[profile] & by_ref.keys()
        memberships.extend({"profile_ref": profile, "release_ref": ref, "seen_at": now, "listed": True} for ref in refs)
        for ref in refs:
            if ref in changed or (profile, ref) not in known_memberships:
                scope = by_artist.setdefault(artist_id, edition_recheck.ReleaseChanges())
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
        await edition_recheck.request(s, artist_id, scope)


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


