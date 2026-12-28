"""Safe, idempotent reconciliation of duplicate `album_id` roots and regional subset releases."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections, registry
from app.catalog.cache import drop_artist_pages
from app.catalog.models import CatalogAlbum, numeric_id
from app.library.artists import Reader, reader_of
from app.matching import versions
from app.matching.normalize import normalize_artist, normalize_title
from app.models.artists import AlbumArtist, ArtistRef
from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef
from app.models.library import AlbumSplitDismissal
from app.models.plays import FavoriteSubject
from app.models.tidy import TidyProposal
from app.tidy import edition_ties
from app.tidy.edition_recheck import whole_tracklist


@dataclass(frozen=True, slots=True)
class _Guards:
    dismissed_album_ids: set[int]
    rejected_pairs: set[tuple[int, int]]
    fav_release_ids: set[int]


def _album_from_json(raw: object) -> CatalogAlbum | None:
    if not isinstance(raw, dict) or not all(raw.get(k) for k in ("ref", "source", "id", "artist", "title")):
        return None
    return CatalogAlbum.model_validate(raw)


def _max_track_count(snaps: list[CatalogAlbum]) -> int:
    return max((len(whole_tracklist(a)) or a.nb_tracks or 0 for a in snaps), default=0)


def _rank_root(
    row: CatalogRelease,
    snaps: list[CatalogAlbum],
    fav_ids: set[int],
) -> tuple[bool, bool, int, bool, bool, int]:
    return (
        row.is_clean_edition,
        any(versions.expanded(a.title) for a in snaps),
        -_max_track_count(snaps),
        row.id not in fav_ids,
        row.album_id is None,
        row.id,
    )


async def _load_guards(s: AsyncSession) -> _Guards:
    dismissed_album_ids = {
        int(aid)
        for row in await s.scalars(select(AlbumSplitDismissal.album_ids))
        for aid in (row or ())
    }
    rejected_pairs: set[tuple[int, int]] = set()
    for sid, to_json in (await s.execute(
        select(TidyProposal.subject_id, TidyProposal.to_json).where(
            TidyProposal.kind == "album_edition",
            TidyProposal.state.in_(("rejected", "reverted")),
        )
    )).all():
        into = (to_json or {}).get("into")
        if isinstance(into, int):
            rejected_pairs.add((int(sid), into))
            rejected_pairs.add((into, int(sid)))
    fav_release_ids = {
        ident
        for raw_ref in await s.scalars(select(FavoriteSubject.ref).where(
            FavoriteSubject.target_type == "album",
            FavoriteSubject.ref.is_not(None),
        ))
        if raw_ref is not None and (ident := numeric_id(raw_ref)) is not None
    }
    return _Guards(dismissed_album_ids, rejected_pairs, fav_release_ids)


async def _load_release_snapshots(
    s: AsyncSession,
    release_ids: list[int],
    rows_by_id: dict[int, CatalogRelease],
) -> tuple[dict[int, list[CatalogAlbum]], set[int]]:
    snaps: dict[int, list[CatalogAlbum]] = defaultdict(list)
    ext_ids: set[int] = set()
    seen_refs: dict[int, set[str]] = defaultdict(set)
    for start in range(0, len(release_ids), 500):
        chunk = release_ids[start : start + 500]
        for rid, ref, raw in (await s.execute(
            select(CatalogReleaseRef.release_id, CatalogReleaseRef.ref, CatalogReleaseRef.album_json).where(
                CatalogReleaseRef.release_id.in_(chunk),
            ).order_by(CatalogReleaseRef.release_id, CatalogReleaseRef.ref)
        )).all():
            if not str(ref).startswith("lib:"):
                ext_ids.add(int(rid))
            parsed = _album_from_json(raw)
            if parsed is not None and parsed.ref not in seen_refs[int(rid)]:
                snaps[int(rid)].append(parsed)
                seen_refs[int(rid)].add(parsed.ref)
    for rid in release_ids:
        row = rows_by_id.get(rid)
        if row is not None and (parsed := _album_from_json(row.album_json)) is not None:
            if parsed.ref not in seen_refs[rid]:
                snaps[rid].append(parsed)
                seen_refs[rid].add(parsed.ref)
    all_albums = [alb for group in snaps.values() for alb in group]
    if all_albums:
        fixed = iter(await corrections.albums(s, all_albums))
        snaps = defaultdict(list, {rid: [next(fixed) for _ in group] for rid, group in snaps.items()})
    return snaps, ext_ids


def _same_album_pair_compatible(
    root_snaps: list[CatalogAlbum],
    sub_snaps: list[CatalogAlbum],
    people: Reader,
) -> bool:
    for a in root_snaps:
        for b in sub_snaps:
            if (
                edition_ties.subset_confirmed(a, b, people)
                or edition_ties.subset_confirmed(b, a, people)
                or edition_ties.deluxe_confirmed(a, b, people)
                or edition_ties.deluxe_confirmed(b, a, people)
                or registry.compatible_album_root(a, b)
            ):
                return True
    return False


async def _fold_pair(
    s: AsyncSession,
    source: CatalogRelease,
    root: CatalogRelease,
    *,
    dry_run: bool,
) -> bool:
    if source.id == root.id or source.merged_into_id is not None or source.edition_of_id is not None:
        return False
    if root.merged_into_id is not None or root.edition_of_id is not None:
        return False
    if root.album_id is not None and source.album_id is not None and root.album_id != source.album_id:
        return False
    if dry_run:
        return True
    if root.album_id is None and source.album_id is not None:
        root.album_id = source.album_id
    await registry.join_editions(s, source, root)
    return True


async def _reconcile_shared_album_ids(
    s: AsyncSession,
    guards: _Guards,
    affected_release_ids: set[int],
    *,
    dry_run: bool,
) -> tuple[int, int, int]:
    dup_album_ids = list(await s.scalars(
        select(CatalogRelease.album_id)
        .where(
            CatalogRelease.album_id.is_not(None),
            CatalogRelease.merged_into_id.is_(None),
            CatalogRelease.edition_of_id.is_(None),
        )
        .group_by(CatalogRelease.album_id)
        .having(func.count(CatalogRelease.id) > 1)
        .order_by(CatalogRelease.album_id)
    ))
    if not dup_album_ids:
        return 0, 0, 0
    rows = list(await s.scalars(select(CatalogRelease).where(
        CatalogRelease.album_id.in_(dup_album_ids),
        CatalogRelease.merged_into_id.is_(None),
        CatalogRelease.edition_of_id.is_(None),
    ).order_by(CatalogRelease.album_id, CatalogRelease.id)))
    by_album: dict[int, list[CatalogRelease]] = defaultdict(list)
    rows_by_id: dict[int, CatalogRelease] = {}
    for row in rows:
        if row.album_id is not None:
            by_album[row.album_id].append(row)
            rows_by_id[row.id] = row
    snaps, ext_ids = await _load_release_snapshots(s, list(rows_by_id), rows_by_id)
    people = await reader_of(s, [alb for group in snaps.values() for alb in group])

    roots_folded = 0
    stubs_merged = 0
    for album_id, group in by_album.items():
        if album_id in guards.dismissed_album_ids:
            continue
        ext_rows = [r for r in group if r.id in ext_ids]
        stub_rows = [r for r in group if r.id not in ext_ids]
        if not ext_rows:
            continue
        ext_rows.sort(key=lambda r: _rank_root(r, snaps.get(r.id, []), guards.fav_release_ids))
        root = ext_rows[0]
        root_snaps = snaps.get(root.id, [])
        for stub in stub_rows:
            if dry_run:
                stubs_merged += 1
                affected_release_ids.update((root.id, stub.id))
                continue
            await s.execute(update(CatalogRelease).where(CatalogRelease.merged_into_id == stub.id).values(merged_into_id=root.id))
            await s.execute(update(CatalogReleaseRef).where(CatalogReleaseRef.release_id == stub.id).values(release_id=root.id))
            stub.merged_into_id = root.id
            stub.album_id = None
            stubs_merged += 1
            affected_release_ids.update((root.id, stub.id))
        for cand in ext_rows[1:]:
            if (root.id, cand.id) in guards.rejected_pairs:
                continue
            cand_snaps = snaps.get(cand.id, [])
            if not _same_album_pair_compatible(root_snaps, cand_snaps, people):
                continue
            if await _fold_pair(s, cand, root, dry_run=dry_run):
                roots_folded += 1
                affected_release_ids.update((root.id, cand.id))
    return len(dup_album_ids), roots_folded, stubs_merged


def _subset_title_key(title: str | None) -> str:
    if not title or versions.expanded(title):
        return ""
    nt = normalize_title(versions.without_expanded(title))
    return nt.latin or nt.text


async def _subset_candidate_ids(s: AsyncSession) -> list[set[int]]:
    profile_to_artist = dict((await s.execute(select(ArtistRef.ref, ArtistRef.artist_id))).all())
    rows = (await s.execute(
        select(
            CatalogRelease.id,
            CatalogReleaseRef.album_json["title"].as_string(),
            CatalogReleaseRef.album_json["artist"].as_string(),
            CatalogReleaseRef.album_json["artist_ref"].as_string(),
            CatalogReleaseRef.album_json["nb_tracks"].as_integer(),
            CatalogReleaseRef.album_json["record_type"].as_string(),
        )
        .join(CatalogReleaseRef, CatalogReleaseRef.release_id == CatalogRelease.id)
        .where(
            CatalogRelease.merged_into_id.is_(None),
            CatalogRelease.edition_of_id.is_(None),
            CatalogRelease.is_clean_edition.is_(False),
            CatalogReleaseRef.has_tracks.is_(True),
            ~CatalogReleaseRef.ref.startswith("lib:"),
        )
    )).all()
    buckets: dict[tuple[str, str], dict[int, int]] = defaultdict(dict)
    for rid, title, artist, artist_ref, nb_tracks, record_type in rows:
        if record_type != "album" or not nb_tracks or nb_tracks < 3:
            continue
        tkey = _subset_title_key(title)
        if not tkey:
            continue
        aid = profile_to_artist.get(artist_ref) if artist_ref else None
        na = normalize_artist(artist or "")
        akeys: list[str] = []
        if aid is not None:
            akeys.append(f"artist:{aid}")
        if na.text:
            akeys.append(f"name:{na.latin or na.text}")
        if not akeys:
            continue
        for akey in akeys:
            prev = buckets[(akey, tkey)].get(int(rid), 0)
            if nb_tracks > prev:
                buckets[(akey, tkey)][int(rid)] = nb_tracks
    groups: list[set[int]] = []
    for counts in buckets.values():
        if len(counts) < 2:
            continue
        vals = sorted(counts.values())
        if vals[-1] > vals[0] and vals[-1] - vals[0] <= max(4, vals[-1] // 5):
            groups.append(set(counts))
        elif len(set(vals)) >= 2:
            has_pair = any(
                1 <= hi - lo <= max(4, hi // 5) and lo * 5 >= hi * 3
                for idx, lo in enumerate(vals)
                for hi in vals[idx + 1 :]
            )
            if has_pair:
                groups.append(set(counts))
    return groups


async def _reconcile_subset_releases(
    s: AsyncSession,
    guards: _Guards,
    affected_release_ids: set[int],
    *,
    dry_run: bool,
) -> int:
    groups = await _subset_candidate_ids(s)
    if not groups:
        return 0
    all_ids = sorted({rid for grp in groups for rid in grp})
    rows_by_id = {
        row.id: row
        for start in range(0, len(all_ids), 500)
        for row in await s.scalars(select(CatalogRelease).where(
            CatalogRelease.id.in_(all_ids[start : start + 500]),
            CatalogRelease.merged_into_id.is_(None),
            CatalogRelease.edition_of_id.is_(None),
        ))
    }
    if not rows_by_id:
        return 0
    snaps, _ = await _load_release_snapshots(s, list(rows_by_id), rows_by_id)
    people = await reader_of(s, [alb for group in snaps.values() for alb in group])
    folded_ids: set[int] = set()
    subset_folded = 0
    for grp in groups:
        active = [rows_by_id[rid] for rid in grp if rid in rows_by_id and rid not in folded_ids]
        if len(active) < 2:
            continue
        active.sort(key=lambda r: (-_max_track_count(snaps.get(r.id, [])), r.id not in guards.fav_release_ids, r.id))
        for small_idx in range(len(active) - 1, 0, -1):
            small = active[small_idx]
            if small.id in folded_ids:
                continue
            small_snaps = snaps.get(small.id, [])
            if not small_snaps or (small.album_id is not None and small.album_id in guards.dismissed_album_ids):
                continue
            for large in active[:small_idx]:
                if large.id in folded_ids or (large.id, small.id) in guards.rejected_pairs:
                    continue
                if large.album_id is not None and large.album_id in guards.dismissed_album_ids:
                    continue
                if large.album_id is not None and small.album_id is not None and large.album_id != small.album_id:
                    continue
                large_snaps = snaps.get(large.id, [])
                if not any(edition_ties.subset_confirmed(a, b, people) for a in large_snaps for b in small_snaps):
                    continue
                if await _fold_pair(s, small, large, dry_run=dry_run):
                    folded_ids.add(small.id)
                    subset_folded += 1
                    affected_release_ids.update((large.id, small.id))
                    break
    return subset_folded


async def _invalidate_artist_pages(s: AsyncSession, release_ids: set[int], *, dry_run: bool) -> int:
    if not release_ids:
        return 0
    ids_list = sorted(release_ids)
    artist_ids: set[int] = set()
    for start in range(0, len(ids_list), 500):
        chunk = ids_list[start : start + 500]
        artist_ids.update(await s.scalars(
            select(ArtistRef.artist_id)
            .join(ArtistCatalogRelease, ArtistCatalogRelease.profile_ref == ArtistRef.ref)
            .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
            .where(CatalogReleaseRef.release_id.in_(chunk))
            .distinct()
        ))
        artist_ids.update(await s.scalars(
            select(AlbumArtist.artist_id)
            .join(CatalogRelease, CatalogRelease.album_id == AlbumArtist.album_id)
            .where(CatalogRelease.id.in_(chunk))
            .distinct()
        ))
    if artist_ids and not dry_run:
        await drop_artist_pages(s, *sorted(artist_ids))
    return len(artist_ids)


async def reconcile_duplicate_album_releases(
    s: AsyncSession,
    *,
    dry_run: bool = False,
) -> dict[str, int]:
    """Consolidate active duplicate `album_id` roots and cross-service strict subset albums."""
    if not dry_run:
        await registry.lock_editions(s)
    guards = await _load_guards(s)
    affected_release_ids: set[int] = set()
    dup_scanned, album_id_folded, stubs_merged = await _reconcile_shared_album_ids(
        s, guards, affected_release_ids, dry_run=dry_run,
    )
    if not dry_run and (album_id_folded or stubs_merged):
        await s.flush()
    subset_folded = await _reconcile_subset_releases(
        s, guards, affected_release_ids, dry_run=dry_run,
    )
    if not dry_run and subset_folded:
        await s.flush()
    pages_invalidated = await _invalidate_artist_pages(s, affected_release_ids, dry_run=dry_run)
    return {
        "duplicate_album_ids_scanned": dup_scanned,
        "album_id_roots_folded": album_id_folded,
        "album_id_stubs_merged": stubs_merged,
        "subset_pairs_folded": subset_folded,
        "artist_pages_invalidated": pages_invalidated,
    }
