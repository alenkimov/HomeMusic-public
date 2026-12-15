"""Stable Hub addresses for releases. External references identify catalog records."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from collections.abc import Iterable

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections, release_links
from app.catalog.identity import edition_pairs, edition_weight
from app.catalog.models import CatalogAlbum, CatalogTrack, numeric_id
from app.catalog.release_links import edition_snapshot
from app.library.artists import Reader, reader_of
from app.library.artwork import album_cover_url
from app.matching.normalize import clean_isrc
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.library import Album, Track, TrackCatalogRef, TrackIsrc

write_lock = asyncio.Lock()


async def by_address(s: AsyncSession, address: str) -> CatalogRelease | None:
    if (ident := numeric_id(address)) is not None:
        row = await s.get(CatalogRelease, ident)
        return await s.get(CatalogRelease, row.merged_into_id) if row and row.merged_into_id else row
    return await s.scalar(
        select(CatalogRelease).join(CatalogReleaseRef).where(CatalogReleaseRef.ref == address)
    )


async def refs(s: AsyncSession, release_id: int) -> list[str]:
    return list(await s.scalars(
        select(CatalogReleaseRef.ref).where(CatalogReleaseRef.release_id == release_id).order_by(CatalogReleaseRef.ref)
    ))


async def lock_editions(s: AsyncSession) -> None:
    await s.execute(select(func.pg_advisory_xact_lock(7013436)))


async def primary(s: AsyncSession, row: CatalogRelease) -> CatalogRelease:
    if row.merged_into_id is not None:
        row = await s.get_one(CatalogRelease, row.merged_into_id)
    return await s.get_one(CatalogRelease, row.edition_of_id) if row.edition_of_id is not None else row


async def editions(s: AsyncSession, root: CatalogRelease) -> list[CatalogRelease]:
    members = list(await s.scalars(select(CatalogRelease).where(
        CatalogRelease.edition_of_id == root.id,
    ).order_by(CatalogRelease.id)))
    return [root, *members]


async def edition_refs(s: AsyncSession, ids: Iterable[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for rid, ref in await s.execute(select(CatalogReleaseRef.release_id, CatalogReleaseRef.ref)
                                   .where(CatalogReleaseRef.release_id.in_(ids)).order_by(CatalogReleaseRef.ref)):
        out.setdefault(rid, []).append(ref)
    return out


async def remember_library(s: AsyncSession, album: Album) -> CatalogRelease:
    await lock_editions(s)
    external = set(await s.scalars(select(Track.catalog["album_ref"].as_string()).where(Track.album_id == album.id)))
    if album.deezer_album_id:
        external.add(f"dz:{album.deezer_album_id}")
    external = {ref for ref in external if ref and ref.partition(":")[0] in {"dz", "ym", "sp", "hm", "mb"}}
    rows = list(await s.scalars(select(CatalogRelease).where(
        CatalogRelease.album_id == album.id, CatalogRelease.merged_into_id.is_(None),
        CatalogRelease.edition_of_id.is_(None),
    ).order_by(CatalogRelease.id)))
    if external:
        rows.extend(await s.scalars(select(CatalogRelease).join(CatalogReleaseRef).where(
            CatalogReleaseRef.ref.in_(external), CatalogRelease.album_id.is_(None),
            CatalogRelease.merged_into_id.is_(None), CatalogRelease.edition_of_id.is_(None),
        ).distinct().order_by(CatalogRelease.id)))
    if not rows:
        snapshot = await library_album(s, album.id)
        assert snapshot is not None
        row = CatalogRelease(album_id=album.id, album_json=snapshot.model_dump(mode="json"))
        s.add(row)
        await s.flush()
        rows = [row]
    root = rows[0]
    if any(row.album_json is None for row in rows):
        snapshot = await library_album(s, album.id)
        assert snapshot is not None
        for row in rows:
            if row.album_json is None:
                row.album_json = snapshot.model_dump(mode="json")
    root.album_id = album.id
    if len(rows) > 1:
        for row in rows[1:]:
            await join_editions(s, row, root)
    await s.execute(insert(CatalogReleaseRef).on_conflict_do_nothing(), [
        {"ref": ref, "release_id": root.id} for ref in sorted(external | {f"lib:{album.id}"})
    ])
    return root


async def join_editions(s: AsyncSession, source: CatalogRelease, root: CatalogRelease) -> list[int]:
    children = (await editions(s, source))[1:]
    attached = await release_links.links(s, [row.id for row in children])
    for row in [source, *children]:
        row.edition_of_id = root.id
        if row.id not in attached:
            row.album_id = None
    await s.flush()
    return [row.id for row in children]


async def with_copy_codes(s: AsyncSession, albums: dict[int, CatalogAlbum]) -> dict[int, CatalogAlbum]:
    """The albums with the recording codes their other catalogs' copies know: a Spotify album has none, its Deezer
    copy has them — and a Deezer single is then told the album's recording by its code."""
    copies: dict[int, list[CatalogAlbum]] = defaultdict(list)
    if albums:
        for ident, snapshot in await s.execute(select(CatalogReleaseRef.release_id, CatalogReleaseRef.album_json).where(
                CatalogReleaseRef.release_id.in_(albums), CatalogReleaseRef.album_json.is_not(None),
                ~CatalogReleaseRef.ref.startswith("lib:"))):
            copies[ident].append(CatalogAlbum.model_validate(snapshot))

    people = await reader_of(s, [*albums.values(), *(c for cs in copies.values() for c in cs)])
    out = {}
    for ident, album in albums.items():
        tracks = list(album.tracks or [])
        for copy in copies.get(ident, []):
            if copy.ref == album.ref or not copy.tracks:
                continue
            for i, j in edition_pairs(tracks, copy.tracks, people):
                if not tracks[i].isrc and copy.tracks[j].isrc:
                    tracks[i] = tracks[i].model_copy(update={"isrc": copy.tracks[j].isrc})
        out[ident] = album.model_copy(update={"tracks": tracks}) if album.tracks else album
    return out


async def _extra_library_tracks(
    s: AsyncSession,
    album_id: int,
    included: list[CatalogRelease],
    catalog_tracks: list[CatalogTrack],
    people: Reader,
) -> list[CatalogTrack]:
    """Owned tracks of `album_id` that are NOT already represented in `catalog_tracks`.

    Matches local library tracks against the catalog tracklist by their confirmed DB identity (`Track.ref`,
    `TrackCatalogRef`, `Track.isrc`, non-censored `TrackIsrc`) across all saved copies of `included` releases,
    falling back to recording identity for untagged local files — independent of local `track_no` ordering.
    """
    local_rows = list(await s.scalars(
        select(Track).where(Track.album_id == album_id).order_by(Track.disc_no, Track.track_no, Track.id)
    ))
    if not local_rows:
        return []
    if not catalog_tracks:
        return [library_track(t) for t in local_rows]

    # Collect all known catalog track refs and ISRCs across the combined catalog tracks and all copy snapshots.
    ref_to_slot: dict[str, int] = {}
    isrc_to_slot: dict[str, int] = {}
    for idx, ct in enumerate(catalog_tracks):
        ref_to_slot[ct.ref] = idx
        if ct.spotify_id:
            ref_to_slot.setdefault(f"sp:{ct.spotify_id}", idx)
        if ct.isrc and (code := clean_isrc(ct.isrc)):
            isrc_to_slot.setdefault(code, idx)

    release_ids = [r.id for r in included]
    copy_refs: set[str] = set()
    copy_isrcs: set[str] = set()
    if release_ids:
        for snapshot in await s.scalars(select(CatalogReleaseRef.album_json).where(
            CatalogReleaseRef.release_id.in_(release_ids),
            CatalogReleaseRef.album_json.is_not(None),
            ~CatalogReleaseRef.ref.startswith("lib:"),
        )):
            for raw_tr in (snapshot or {}).get("tracks") or ():
                if ref := raw_tr.get("ref"):
                    copy_refs.add(ref)
                if sp_id := raw_tr.get("spotify_id"):
                    copy_refs.add(f"sp:{sp_id}")
                if raw_isrc := raw_tr.get("isrc"):
                    if code := clean_isrc(raw_isrc):
                        copy_isrcs.add(code)

    local_ids = [t.id for t in local_rows]
    cat_refs_by_track: dict[int, set[str]] = defaultdict(set)
    for tid, ref in await s.execute(select(TrackCatalogRef.track_id, TrackCatalogRef.ref).where(
        TrackCatalogRef.track_id.in_(local_ids)
    )):
        cat_refs_by_track[tid].add(ref)
    isrcs_by_track: dict[int, set[str]] = defaultdict(set)
    for tid, raw in await s.execute(select(TrackIsrc.track_id, TrackIsrc.isrc).where(
        TrackIsrc.track_id.in_(local_ids), TrackIsrc.censored.is_(False)
    )):
        if code := clean_isrc(raw):
            isrcs_by_track[tid].add(code)

    matched_slots: set[int] = set()
    unresolved: list[CatalogTrack] = []
    for t in local_rows:
        t_refs = set(cat_refs_by_track.get(t.id, ()))
        if t.ref:
            t_refs.add(t.ref)
        t_isrcs = set(isrcs_by_track.get(t.id, ()))
        if t.isrc and (code := clean_isrc(t.isrc)):
            t_isrcs.add(code)
        slot = next((ref_to_slot[r] for r in t_refs if r in ref_to_slot), None)
        if slot is None:
            slot = next((isrc_to_slot[c] for c in t_isrcs if c in isrc_to_slot), None)
        if slot is not None:
            matched_slots.add(slot)
            continue
        if (t_refs & copy_refs) or (t_isrcs & copy_isrcs):
            continue
        unresolved.append(library_track(t))

    extras: list[CatalogTrack] = []
    for lib_tr in unresolved:
        best_i = max(
            (i for i in range(len(catalog_tracks)) if i not in matched_slots
             and edition_weight(catalog_tracks[i], lib_tr, people) > 0),
            key=lambda i: edition_weight(catalog_tracks[i], lib_tr, people),
            default=None,
        )
        if best_i is not None:
            matched_slots.add(best_i)
        else:
            extras.append(lib_tr)
    return extras


async def combined_edition(s: AsyncSession, rows: list[CatalogRelease], *, include_attached: bool = True) -> CatalogAlbum:
    attached = await release_links.links(s, [row.id for row in rows[1:]])
    included = [row for row in rows if not row.is_clean_edition and (include_attached or row.id not in attached)]
    if not included:
        included = [rows[0]]
    albums = await corrections.albums(s, [edition_snapshot(row) for row in included])
    head, *rest = [album for row, album in zip(included, albums, strict=True) if row.id not in attached]
    library = await library_album(s, rows[0].album_id, with_tracks=False) if rows[0].album_id is not None else None
    records = [record for record in [head, *rest] if record.source != "nd"]

    people = await reader_of(s, [*records, *albums])
    tracks: list[CatalogTrack] = []
    for record in records:
        incoming = list({track.ref: track for track in record.tracks or []}.values())
        used = {j for _, j in edition_pairs(tracks, incoming, people)}
        seen = {track.ref for track in tracks}
        tracks.extend(track for j, track in enumerate(incoming) if j not in used and track.ref not in seen)
    if rows[0].album_id is not None:
        tracks.extend(await _extra_library_tracks(s, rows[0].album_id, included, tracks, people))
    positions: Counter[int] = Counter()
    ordered = []
    for track in tracks:
        disc = track.disc_no or 1
        positions[disc] += 1
        ordered.append(track.model_copy(update={"track_no": positions[disc]}))
    at = {track.ref: i for i, track in enumerate(ordered)}
    for row, album in zip(included, albums, strict=True):
        if row.id not in attached:
            continue
        for track in album.tracks or []:
            link = attached[row.id].get(track.ref)
            if link is None:
                continue
            if link.relation == "same":
                if (pos := at.get(link.album_track_ref)) is not None:
                    original = ordered[pos]
                    names = list(dict.fromkeys([*original.alternate_titles, track.title, *track.alternate_titles]))
                    ordered[pos] = original.model_copy(update={"alternate_titles": [n for n in names if n != original.title]})
                continue
            match = next((i for i, t in enumerate(ordered) if release_links.recording_weight(t, track, people)), None)
            if match is None:
                ordered.append(track.model_copy(update={"album_bonus": True, "track_no": None, "disc_no": None}))
            elif ordered[match].album_bonus and track.explicit is True and ordered[match].explicit is not True:
                ordered[match] = track.model_copy(update={"album_bonus": True, "track_no": None, "disc_no": None})
    return head.model_copy(update={
        "title": library.title if library else head.title,
        "cover_url": (library.cover_url if library else None) or head.cover_url,
        "alternate_titles": list(dict.fromkeys([*head.alternate_titles, *(a.title for a in rest)])),
        "tracks": ordered if (library is not None or any(record.tracks is not None for record in records)) else None,
        "nb_tracks": len(ordered) if ordered else head.nb_tracks,
    })


async def addresses(
    s: AsyncSession, catalog_refs: Iterable[str], album_ids: Iterable[int] = (),
) -> tuple[dict[str, int], dict[int, int]]:
    catalog, local = list(set(catalog_refs)), list(set(album_ids))
    out_refs, out_local = {}, {}
    for start in range(0, len(catalog), 500):
        out_refs.update((await s.execute(select(CatalogReleaseRef.ref, func.coalesce(
            CatalogRelease.edition_of_id, CatalogRelease.id)).join(CatalogRelease)
                                        .where(CatalogReleaseRef.ref.in_(catalog[start:start + 500])))).all())
    for start in range(0, len(local), 500):
        rows = await s.execute(select(CatalogRelease.album_id, CatalogRelease.id).where(
            CatalogRelease.album_id.in_(local[start:start + 500]), CatalogRelease.merged_into_id.is_(None),
            CatalogRelease.edition_of_id.is_(None),
        ).order_by(CatalogRelease.id))
        for aid, rid in rows:
            out_local.setdefault(aid, rid)
    return out_refs, out_local


async def remember(
    s: AsyncSession, album: CatalogAlbum, external: Iterable[str], album_id: int | None = None,
    *, create: bool = True,
) -> CatalogRelease | None:
    """Register an opened release, or merge already registered addresses of confirmed duplicates."""
    await lock_editions(s)
    external = set(external)
    rows = list(await s.scalars(select(CatalogRelease).join(CatalogReleaseRef).where(
        CatalogReleaseRef.ref.in_(external), CatalogRelease.merged_into_id.is_(None),
    ).distinct().order_by(CatalogRelease.id)))
    if album_id is not None:
        # Share the unbound library address when the catalog record is identified.
        # An album assembled manually may contain several otherwise distinct releases.
        local = await s.scalar(select(CatalogRelease).where(
            CatalogRelease.album_id == album_id, CatalogRelease.merged_into_id.is_(None),
            ~select(CatalogReleaseRef.ref).where(CatalogReleaseRef.release_id == CatalogRelease.id).exists(),
        ).order_by(CatalogRelease.id).limit(1))
        if local and local not in rows:
            rows = sorted([*rows, local], key=lambda r: r.id)
    if not rows and not create:
        return None
    protected = []
    if rows:
        ids = [row.id for row in rows]
        parents = set(await s.scalars(select(CatalogRelease.edition_of_id).where(CatalogRelease.edition_of_id.in_(ids))))
        protected = [row for row in rows if row.edition_of_id is not None or row.id in parents]
        if protected:
            origin = await s.get(CatalogReleaseRef, album.ref)
            release = next((row for row in protected if origin and row.id == origin.release_id), protected[0])
            rows = [release, *(row for row in rows if row not in protected)]
    release = rows[0] if rows else CatalogRelease(album_id=album_id)
    if not rows:
        s.add(release)
        await s.flush()
    if release.edition_of_id is None:
        release.album_id = album_id if album_id is not None else next((r.album_id for r in rows if r.album_id), None)
    if release.album_json is None or (album.tracks is not None and not protected):
        snapshot = album.model_dump(mode="json")
        for track in snapshot["tracks"] or []:
            track.pop("spotify_plays", None)
        release.album_json = snapshot
    retired = [r.id for r in rows[1:]]
    if retired:
        await s.execute(update(CatalogRelease).where(CatalogRelease.merged_into_id.in_(retired))
                        .values(merged_into_id=release.id))
        await s.execute(update(CatalogReleaseRef).where(CatalogReleaseRef.release_id.in_(retired))
                        .values(release_id=release.id))
        for row in rows[1:]:
            row.merged_into_id = release.id
    if external:
        await s.execute(insert(CatalogReleaseRef).on_conflict_do_nothing(), [
            {"ref": ref, "release_id": release.id} for ref in external
        ])
    await s.flush()
    return release


async def opened(s: AsyncSession, album: CatalogAlbum, external: Iterable[str], album_id: int | None) -> CatalogRelease:
    async with write_lock:
        row = await remember(s, album, external, album_id)
        await s.commit()
        assert row is not None
        return row


async def library_album(s: AsyncSession, album_id: int, *, with_tracks: bool = True) -> CatalogAlbum | None:
    album = await s.get(Album, album_id)
    if album is None:
        return None

    rows = (await s.scalars(select(Track).where(Track.album_id == album_id)
                            .order_by(Track.disc_no, Track.track_no, Track.id))).all() if with_tracks else []
    kind = {"single": "single", "ep": "ep", "compilation": "compile"}.get(album.release_type, "album")
    return CatalogAlbum(
        ref=f"lib:{album.id}", id=str(album.id), source="nd", title=album.title, artist=album.album_artist,
        year=album.year, record_type=kind, genre=album.genre, upc=album.upc, cover_url=album_cover_url(album),
        tracks=[library_track(t) for t in rows] if with_tracks else None,
    )


def library_track(track: Track) -> CatalogTrack:
    saved = track.catalog or {}
    return CatalogTrack.model_validate({
        **saved, "ref": f"lib:{track.id}", "id": str(track.id), "source": "nd",
        "title": track.title, "artist": track.artist, "album_title": track.album,
        "album_ref": f"lib:{track.album_id}" if track.album_id else saved.get("album_ref"),
        "duration_s": track.duration_s, "track_no": track.track_no, "disc_no": track.disc_no, "isrc": track.isrc,
    })


def kept_snapshot(album: CatalogAlbum, previous: dict | None) -> dict:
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
