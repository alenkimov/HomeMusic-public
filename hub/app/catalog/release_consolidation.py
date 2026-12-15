"""The copies of one release the catalogs keep found to be one: pairs of a bucket compared with their tracklists
whole (asked of the catalogs where missing), and joined."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from itertools import combinations

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import release_matches, release_records
from app.catalog.models import CatalogAlbum, CatalogNotFound
from app.catalog.registry import kept_snapshot
from app.catalog.release_matches import (
    TRACKLIST_FETCHES,
    groups_for,
    same_kind,
    same_release,
    save_pairs,
    track_count,
)
from app.errors import EXTERNAL_ERRORS
from app.library import artists
from app.matching import versions
from app.models.artists import Artist, ArtistRef
from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef

log = logging.getLogger(__name__)


async def _with_tracklists(s: AsyncSession, pairs: list[tuple[CatalogAlbum, CatalogAlbum]]
                           ) -> list[tuple[CatalogAlbum, CatalogAlbum]]:
    """The pairs, each copy with its tracklist whole: one given without it is asked of its catalog (a few at a time,
    a few in all) and kept with the copy (`CatalogReleaseRef.album_json`), so it is asked once. A copy whose
    tracklist cannot be had is left out — its pairs wait for another look."""

    whole = lambda a: bool(a.tracks) and len(a.tracks) == track_count(a)  # noqa: E731
    wanted = list(dict.fromkeys(a.ref for pair in pairs for a in pair if not whole(a)))[:TRACKLIST_FETCHES]
    if not wanted:
        return [(a, b) for a, b in pairs if whole(a) and whole(b)]
    gate = asyncio.Semaphore(4)

    async def fetch(ref: str) -> CatalogAlbum | None:
        try:
            async with gate, asyncio.timeout(8):
                return await release_records.get_album(ref)
        except (HTTPException, CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:  # the catalog is away, or knows it no more: another look will ask
            log.info("release %s: no tracklist for comparison: %r", ref, e)
            return None

    got = {ref: album for ref, album in zip(wanted, await asyncio.gather(*(fetch(r) for r in wanted)), strict=True)
           if album is not None and whole(album)}
    if got:
        rows = (await s.execute(select(CatalogReleaseRef).where(CatalogReleaseRef.ref.in_(got)))).scalars().all()
        for row in rows:
            row.album_json = kept_snapshot(got[row.ref], row.album_json)
        aids = list(await s.scalars(
            select(ArtistRef.artist_id)
            .join(ArtistCatalogRelease, ArtistCatalogRelease.profile_ref == ArtistRef.ref)
            .where(ArtistCatalogRelease.release_ref.in_(got))
            .distinct()
        ))
        if aids:
            await s.execute(update(Artist).where(Artist.id.in_(aids)).values(editions_dirty=True))
        await s.flush()

    def filled(a: CatalogAlbum) -> CatalogAlbum | None:
        if whole(a):
            return a
        full = got.get(a.ref)
        return a.model_copy(update={"tracks": full.tracks, "nb_tracks": full.nb_tracks}) if full else None

    out = []
    for a, b in pairs:
        left, right = filled(a), filled(b)
        if left and right:
            out.append((left, right))
    return out


async def consolidation_pairs(s: AsyncSession, releases: dict[int, list[CatalogAlbum]], *, fetch_covers: bool = False,
                              affected: set[int] | None = None) -> list[tuple[CatalogAlbum, CatalogAlbum]]:
    title_buckets: dict[tuple[str, int], list[tuple[int, CatalogAlbum]]] = defaultdict(list)
    date_buckets: dict[tuple[str, int], list[tuple[int, CatalogAlbum]]] = defaultdict(list)
    for ident, copies in releases.items():
        for album in copies:
            # a copy whose catalog gave no tracklist with its artist's page (Yandex) is in its bucket too, by the
            # number of tracks it says it has: its tracklist is asked for when it has a pair to be compared with
            if (count := track_count(album)):
                title_buckets[(artists.fold(versions.release_title(album.title)), count)].append((ident, album))
                if album.release_date and not (album.release_date.month == 1 and album.release_date.day == 1):
                    date_buckets[(album.release_date.isoformat(), count)].append((ident, album))
    seen_pairs: set[tuple[str, str]] = set()
    pairs: list[tuple[CatalogAlbum, CatalogAlbum]] = []
    for bucket in (*title_buckets.values(), *date_buckets.values()):
        if affected is not None and not any(i in affected for i, _ in bucket):
            continue
        for (left, a), (right, b) in combinations(bucket, 2):
            if left == right or not same_kind(a, b):
                continue
            key = (a.ref, b.ref) if a.ref < b.ref else (b.ref, a.ref)
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            pairs.append((a, b))
    if not pairs:
        return []
    pairs = await _with_tracklists(s, pairs)
    refs = {a.ref for pair in pairs for a in pair}
    saved = await groups_for(s, refs)
    people = await artists.reader_of(s, [a for pair in pairs for a in pair])
    owners = dict((await s.execute(
        select(CatalogReleaseRef.ref, CatalogRelease.album_id).join(CatalogRelease)
        .where(CatalogReleaseRef.ref.in_(refs))
    )).all())
    pictures: dict[str, asyncio.Task[bytes | None]] = {}
    cover_gate = asyncio.Semaphore(4)

    async def load(album: CatalogAlbum) -> bytes | None:
        async with cover_gate:
            try:
                async with asyncio.timeout(4):
                    return await release_matches.kept_cover(album) or (await release_matches.cover_of(album) if fetch_covers else None)
            except (OSError, ValueError, TimeoutError):
                return None

    async def cover(album: CatalogAlbum) -> bytes | None:
        if album.ref not in pictures:
            pictures[album.ref] = asyncio.create_task(load(album))
        return await pictures[album.ref]

    async def check(a: CatalogAlbum, b: CatalogAlbum) -> tuple[CatalogAlbum, CatalogAlbum] | None:
        if any(other.ref == b.ref for other in saved.get(a.ref, [])):
            return None
        if owners.get(a.ref) and owners.get(b.ref) and owners[a.ref] != owners[b.ref]:
            return None
        verdict = await same_release(a, b, cover, people)
        if verdict.one:
            log.info("releases %s and %s are one: %s", a.ref, b.ref, verdict.why)
            return a, b
        return None

    checked = await asyncio.gather(*(check(a, b) for a, b in pairs))
    return [pair for pair in checked if pair]


async def consolidate(s: AsyncSession, releases: dict[int, list[CatalogAlbum]], *, fetch_covers: bool = False,
                      affected: set[int] | None = None) -> bool:
    """Reconcile complete saved copies of a named edition, including duplicate provider IDs."""
    matches = await consolidation_pairs(s, releases, fetch_covers=fetch_covers, affected=affected)
    if not matches:
        return False
    people = await artists.reader_of(s, [a for pair in matches for a in pair])
    return await save_pairs(s, matches, people=people)
