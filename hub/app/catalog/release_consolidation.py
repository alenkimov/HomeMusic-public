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

from app.catalog import registry, release_matches, release_records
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
from app.matching.normalize import isrc_conflicts
from app.models.artists import Artist, ArtistRef
from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef

log = logging.getLogger(__name__)


def _is_whole(album: CatalogAlbum) -> bool:
    return bool(album.tracks) and len(album.tracks) == track_count(album)


async def _with_tracklists(s: AsyncSession, pairs: list[tuple[CatalogAlbum, CatalogAlbum]]
                           ) -> list[tuple[CatalogAlbum, CatalogAlbum]]:
    """The pairs, each copy with its tracklist whole: one given without it is asked of its catalog (a few at a time,
    a few in all) and kept with the copy (`CatalogReleaseRef.album_json`), so it is asked once. A copy whose
    tracklist cannot be had is left out — its pairs wait for another look."""

    wanted = list(dict.fromkeys(a.ref for pair in pairs for a in pair if not _is_whole(a)))[:TRACKLIST_FETCHES]
    if not wanted:
        return [(a, b) for a, b in pairs if _is_whole(a) and _is_whole(b)]
    gate = asyncio.Semaphore(4)

    async def fetch(ref: str) -> CatalogAlbum | None:
        try:
            async with gate, asyncio.timeout(8):
                return await release_records.get_album(ref)
        except (HTTPException, CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:  # the catalog is away, or knows it no more: another look will ask
            log.info("release %s: no tracklist for comparison: %r", ref, e)
            return None

    got = {ref: album for ref, album in zip(wanted, await asyncio.gather(*(fetch(r) for r in wanted)), strict=True)
           if album is not None and _is_whole(album)}
    if got:
        # Acquire editions lock before writing CatalogReleaseRef and commit immediately so row locks are never
        # held across cover fetches or into save_pairs() (prevents AB-BA deadlock with concurrent remember()).
        await registry.lock_editions(s)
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
        await s.commit()

    def filled(a: CatalogAlbum) -> CatalogAlbum | None:
        if _is_whole(a):
            return a
        full = got.get(a.ref)
        return a.model_copy(update={"tracks": full.tracks, "nb_tracks": full.nb_tracks}) if full else None

    out = []
    for a, b in pairs:
        left, right = filled(a), filled(b)
        if left and right:
            out.append((left, right))
    return out


async def consolidation_pairs(
    s: AsyncSession,
    releases: dict[int, list[CatalogAlbum]],
    *,
    fetch_covers: bool = False,
    fetch_tracklists: bool = True,
    affected: set[int] | None = None,
) -> list[tuple[CatalogAlbum, CatalogAlbum]]:
    title_buckets: dict[tuple[str, int], list[tuple[int, CatalogAlbum]]] = defaultdict(list)
    year_buckets: dict[tuple[int, int], list[tuple[int, CatalogAlbum]]] = defaultdict(list)
    upc_buckets: dict[tuple[str, int], list[tuple[int, CatalogAlbum]]] = defaultdict(list)
    cover_buckets: dict[tuple[str, int], list[tuple[int, CatalogAlbum]]] = defaultdict(list)
    isrc_buckets: dict[tuple[str, int], list[tuple[int, CatalogAlbum]]] = defaultdict(list)
    owner_of: dict[str, int] = {}
    for ident, copies in releases.items():
        for album in copies:
            owner_of[album.ref] = ident
            count = track_count(album)
            if not count:
                continue
            folded = artists.fold(versions.release_title(album.title))
            if folded:
                title_buckets[(folded, count)].append((ident, album))
            if album.release_date:
                year_buckets[(album.release_date.year, count)].append((ident, album))
            upc = release_matches._upc(album)
            if upc:
                upc_buckets[(upc, count)].append((ident, album))
            for url in (album.cover_small_url, album.cover_url):
                if url:
                    cover_buckets[(url, count)].append((ident, album))
            if album.tracks and len(album.tracks) == count:
                for tr in album.tracks:
                    if tr.isrc and (code := release_matches.clean_isrc(tr.isrc)):
                        isrc_buckets[(code, count)].append((ident, album))
    seen_pairs: set[tuple[str, str]] = set()
    pairs: list[tuple[CatalogAlbum, CatalogAlbum]] = []

    def add_pair(a: CatalogAlbum, b: CatalogAlbum, *, require_kind: bool = True) -> None:
        if require_kind and not same_kind(a, b) and not release_matches._same_master_proof(a, b):
            return
        key = (a.ref, b.ref) if a.ref < b.ref else (b.ref, a.ref)
        if key in seen_pairs:
            return
        seen_pairs.add(key)
        pairs.append((a, b))

    for bucket, req_kind in (
        *( (b, False) for b in upc_buckets.values() ),
        *( (b, False) for b in isrc_buckets.values() ),
        *( (b, True) for b in title_buckets.values() ),
        *( (b, True) for b in cover_buckets.values() ),
    ):
        if len(bucket) < 2 or (affected is not None and not any(i in affected for i, _ in bucket)):
            continue
        for (left, a), (right, b) in combinations(bucket, 2):
            if left != right:
                add_pair(a, b, require_kind=req_kind)

    for bucket in year_buckets.values():
        if len(bucket) < 2 or (affected is not None and not any(i in affected for i, _ in bucket)):
            continue
        for (left, a), (right, b) in combinations(bucket, 2):
            if left != right and release_matches._catalog_dates(a, b):
                add_pair(a, b, require_kind=True)

    if not pairs:
        return []
    if fetch_tracklists:
        # Keep pairs provable offline (identical UPC or already whole) + fetch missing tracklists for the rest.
        offline_ready = [(a, b) for a, b in pairs if (_is_whole(a) and _is_whole(b)) or release_matches._same_upc(a, b)]
        need_fetch = [(a, b) for a, b in pairs if not ((_is_whole(a) and _is_whole(b)) or release_matches._same_upc(a, b))]
        fetched = await _with_tracklists(s, need_fetch) if need_fetch else []
        pairs = [*offline_ready, *fetched]
    if not pairs:
        return []
    refs = {a.ref for pair in pairs for a in pair}
    saved = await groups_for(s, refs)
    people = await artists.reader_of(s, [a for pair in pairs for a in pair])
    owners = dict((await s.execute(
        select(CatalogReleaseRef.ref, CatalogRelease.album_id).join(CatalogRelease)
        .where(CatalogReleaseRef.ref.in_(refs))
    )).all())
    # Load all peer CatalogReleaseRef snapshots attached to each candidate's release so conflicting
    # copies on a release (even ones not listed under ArtistCatalogRelease) prevent unsafe merges.
    rel_ids = {owner_of[r] for r in refs if r in owner_of}
    peers_by_rel: dict[int, list[CatalogAlbum]] = defaultdict(list)
    if rel_ids:
        for rid, snap in (await s.execute(
            select(CatalogReleaseRef.release_id, CatalogReleaseRef.album_json)
            .where(CatalogReleaseRef.release_id.in_(rel_ids), CatalogReleaseRef.album_json.is_not(None))
        )).all():
            if isinstance(snap, dict) and all(snap.get(k) for k in ("ref", "source", "id", "artist")):
                peers_by_rel[rid].append(CatalogAlbum.model_validate(snap))
    pictures: dict[str, asyncio.Task[bytes | None]] = {}
    cover_gate = asyncio.Semaphore(4)

    async def load(album: CatalogAlbum) -> bytes | None:
        async with cover_gate:
            try:
                async with asyncio.timeout(4):
                    if pix := await release_matches.kept_cover(album):
                        return pix
                    # Fall back to a cached cover already attached to another peer copy on the same release root.
                    if (rid := owner_of.get(album.ref)) is not None:
                        for peer in peers_by_rel.get(rid, ()):
                            if peer.ref != album.ref and (pix := await release_matches.kept_cover(peer)):
                                return pix
                    return await release_matches.cover_of(album) if fetch_covers else None
            except (OSError, ValueError, TimeoutError):
                return None

    async def cover(album: CatalogAlbum) -> bytes | None:
        if album.ref not in pictures:
            pictures[album.ref] = asyncio.create_task(load(album))
        return await pictures[album.ref]

    async def _peers_isrc_conflict(xa: CatalogAlbum, xb: CatalogAlbum) -> bool:
        if not (_is_whole(xa) and _is_whole(xb)):
            return False
        if (
            release_matches._same_upc(xa, xb)
            or release_matches._strong_isrc_match(xa, xb)
            or release_matches._majority_isrc_match(xa, xb)
        ):
            return False
        la, lb = release_matches._ordered(xa), release_matches._ordered(xb)
        if len(la) != len(lb):
            return False
        if not any(isrc_conflicts(tx.isrc, ty.isrc) for tx, ty in zip(la, lb, strict=True)):
            return False
        # Regional distributor re-uploads carry different UPCs & ISRCs on the exact same album/cover/tracks.
        if (
            release_matches._catalog_dates(xa, xb)
            and release_matches._regional_reupload_tracks_match(xa, xb)
            and await release_matches._same_cover_picture(xa, xb, cover) is True
        ):
            return False
        return True

    async def check(a: CatalogAlbum, b: CatalogAlbum) -> tuple[CatalogAlbum, CatalogAlbum] | None:
        if any(other.ref == b.ref for other in saved.get(a.ref, [])):
            return None
        if owners.get(a.ref) and owners.get(b.ref) and owners[a.ref] != owners[b.ref]:
            return None
        # Do not merge two release groups if any already-grouped peer copy on either side has a direct ISRC conflict.
        peers_a = peers_by_rel.get(owner_of[a.ref], [a]) if a.ref in owner_of else [a]
        peers_b = peers_by_rel.get(owner_of[b.ref], [b]) if b.ref in owner_of else [b]
        if len(peers_a) > 1 or len(peers_b) > 1:
            for xa in peers_a:
                for xb in peers_b:
                    if await _peers_isrc_conflict(xa, xb):
                        return None
        verdict = await same_release(a, b, cover, people, allow_trackless=True)
        if verdict.one:
            log.info("releases %s and %s are one: %s", a.ref, b.ref, verdict.why)
            return a, b
        return None

    checked = await asyncio.gather(*(check(a, b) for a, b in pairs))
    return [pair for pair in checked if pair]


async def consolidate(
    s: AsyncSession,
    releases: dict[int, list[CatalogAlbum]],
    *,
    fetch_covers: bool = False,
    fetch_tracklists: bool = True,
    affected: set[int] | None = None,
) -> bool:
    """Reconcile saved copies of a named edition, including duplicate provider IDs and offline-provable pairs."""
    matches = await consolidation_pairs(
        s, releases, fetch_covers=fetch_covers, fetch_tracklists=fetch_tracklists, affected=affected,
    )
    if not matches:
        return False
    people = await artists.reader_of(s, [a for pair in matches for a in pair])
    return await save_pairs(s, matches, people=people)
