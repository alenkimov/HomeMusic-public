"""Stable Hub addresses for releases. External references identify catalog records."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable

from sqlalchemy import any_, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections, release_links
from app.catalog.identity import edition_pairs, edition_weight, match_edition_tracks
from app.catalog.models import CATALOGS, CatalogAlbum, CatalogTrack, numeric_id
from app.library.artists import Reader, reader_of
from app.library.artwork import album_cover_url
from app.matching import versions
from app.matching.normalize import clean_isrc, isrc_conflicts, normalize_artist, normalize_title, same_version
from app.matching.score import artist_sim
from app.models.catalog import CatalogCleanIsrc, CatalogRelease, CatalogReleaseRef
from app.models.library import Album, AlbumSplitDismissal, Track, TrackCatalogRef, TrackIsrc
from app.models.plays import FavoriteSubject
from app.models.tidy import TidyProposal


async def _resolve_merged(s: AsyncSession, row: CatalogRelease | None) -> CatalogRelease | None:
    seen: set[int] = set()
    while row is not None and row.merged_into_id is not None and row.id not in seen:
        seen.add(row.id)
        nxt = await s.get(CatalogRelease, row.merged_into_id)
        if nxt is None:
            break
        row = nxt
    return row


async def by_address(s: AsyncSession, address: str) -> CatalogRelease | None:
    if (ident := numeric_id(address)) is not None:
        return await _resolve_merged(s, await s.get(CatalogRelease, ident))
    row = await s.scalar(
        select(CatalogRelease).join(CatalogReleaseRef).where(CatalogReleaseRef.ref == address)
    )
    return await _resolve_merged(s, row)


async def refs(s: AsyncSession, release_id: int) -> list[str]:
    return list(await s.scalars(
        select(CatalogReleaseRef.ref).where(CatalogReleaseRef.release_id == release_id).order_by(CatalogReleaseRef.ref)
    ))


async def lock_editions(s: AsyncSession) -> None:
    await s.execute(select(func.pg_advisory_xact_lock(7013436)))


async def primary(s: AsyncSession, row: CatalogRelease) -> CatalogRelease:
    resolved = await _resolve_merged(s, row)
    assert resolved is not None
    seen: set[int] = set()
    while resolved.edition_of_id is not None and resolved.id not in seen:
        seen.add(resolved.id)
        parent = await _resolve_merged(s, await s.get(CatalogRelease, resolved.edition_of_id))
        if parent is None:
            break
        resolved = parent
    return resolved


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


def is_single_hijack(local: Album, local_tracks: int, release: CatalogAlbum | dict[str, object] | None) -> bool:
    """True when a 1-2 track single folder (e.g. 'но ты') does not match a differently-named multi-track
    album (e.g. 'rawlove', 14 tracks) and should NOT overwrite that album's title/cover or steal its album_id."""
    if release is None or local_tracks > 2:
        return False
    if isinstance(release, CatalogAlbum):
        rtitle = release.title
        nb = release.nb_tracks or (len(release.tracks) if release.tracks else 0)
        track_titles = {normalize_title(t.title).text for t in release.tracks or [] if t.title}
    else:
        rtitle = str(release.get("title") or "")
        raw_trs = release.get("tracks")
        trs = raw_trs if isinstance(raw_trs, list) else []
        raw_nb = release.get("nb_tracks")
        nb = raw_nb if isinstance(raw_nb, int) else len(trs)
        track_titles = {
            normalize_title(str(t.get("title") or "")).text
            for t in trs
            if isinstance(t, dict) and t.get("title")
        }
    if nb < 3 or not rtitle or not local.title:
        return False
    rt_k = normalize_title(rtitle).text
    at_k = normalize_title(local.title).text
    if not rt_k or not at_k or rt_k == at_k or rt_k in at_k or at_k in rt_k:
        return False
    return local.release_type == "single" or at_k in track_titles


async def library_external_refs(s: AsyncSession, album_id: int) -> list[str]:
    """External catalog album refs (`sp:`, `am:`, `dz:`, `ym:`) known on tracks or the album itself."""
    counts: Counter[str] = Counter()
    for raw in await s.scalars(select(Track.catalog["album_ref"].as_string()).where(Track.album_id == album_id)):
        if raw and ":" in raw and raw.partition(":")[0] in CATALOGS:
            counts[raw] += 1
    album = await s.get(Album, album_id)
    if album is not None and album.deezer_album_id:
        counts[f"dz:{album.deezer_album_id}"] += 1
    return [ref for ref, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


async def find_external_release(
    s: AsyncSession,
    album_id: int,
    local_ext: Iterable[str] = (),
) -> CatalogRelease | None:
    """Find an existing external `CatalogRelease` root for a local library `Album`.

    Checks direct catalog refs (`Track.catalog['album_ref']` / `deezer_album_id`) first,
    then falls back to an indexed `(title_key, artist)` lookup in `CatalogReleaseRef`
    verified for track/release-type compatibility (handles Spotify re-editions whose old
    album ref 404s while the canonical release is already stored under another ref).
    """
    album = await s.get(Album, album_id)
    if album is None or not album.title:
        return None
    local_tracks = list(await s.scalars(select(Track).where(Track.album_id == album_id)))
    ext_list = [r for r in dict.fromkeys(local_ext) if ":" in r and r.partition(":")[0] in CATALOGS]
    if ext_list:
        by_ref, _ = await addresses(s, ext_list)
        for ref in ext_list:
            rid = by_ref.get(ref)
            if rid is None:
                continue
            cand = await by_address(s, str(rid))
            if cand is not None:
                cand = await primary(s, cand)
                if cand.album_id in (None, album_id) and not is_single_hijack(album, len(local_tracks), cand.album_json):
                    return cand

    title_key = normalize_title(album.title).text
    artist_key = normalize_artist(album.album_artist)
    if not title_key or not artist_key:
        return None

    cand_rows = list(await s.scalars(
        select(CatalogRelease)
        .join(CatalogReleaseRef, CatalogReleaseRef.release_id == CatalogRelease.id)
        .where(
            CatalogReleaseRef.title_key == title_key,
            CatalogReleaseRef.is_solo.is_(True),
            ~CatalogReleaseRef.ref.startswith("lib:"),
            CatalogRelease.merged_into_id.is_(None),
            CatalogRelease.edition_of_id.is_(None),
        )
        .distinct()
        .order_by(CatalogRelease.id)
        .limit(30)
    ))
    if not cand_rows:
        return None

    local_isrcs = {c for t in local_tracks if (c := clean_isrc(t.isrc))}
    local_refs = {t.ref for t in local_tracks if t.ref}
    local_titles = {normalize_title(t.title).text for t in local_tracks if t.title}
    max_track_no = max((t.track_no or 0 for t in local_tracks), default=0)
    expects_multi = len(local_tracks) > 1 or max_track_no > 1

    best: tuple[tuple[int, int, int, int, int], CatalogRelease] | None = None
    for cand in cand_rows:
        if cand.album_id not in (None, album_id):
            continue
        aj = cand.album_json
        if not isinstance(aj, dict):
            continue
        if normalize_artist(str(aj.get("artist") or "")) != artist_key:
            continue
        raw_tracks = aj.get("tracks")
        tracks_list = raw_tracks if isinstance(raw_tracks, list) else []
        raw_nb = aj.get("nb_tracks")
        nb_tracks: int = raw_nb if isinstance(raw_nb, int) else len(tracks_list)
        # Never bind a multi-track album (or a track numbered #8) to a 1-track single of the same name.
        if expects_multi and nb_tracks == 1:
            continue
        track_hits = 0
        for raw_t in tracks_list:
            if not isinstance(raw_t, dict):
                continue
            t_isrc = clean_isrc(str(raw_t.get("isrc") or ""))
            t_ref = str(raw_t.get("ref") or "")
            t_title = normalize_title(str(raw_t.get("title") or "")).text
            if (t_isrc and t_isrc in local_isrcs) or (t_ref and t_ref in local_refs) or (t_title and t_title in local_titles):
                track_hits += 1
        cand_year = aj.get("year") if isinstance(aj.get("year"), int) else None
        year_match = 1 if (album.year and cand_year and abs(album.year - cand_year) <= 1) else 0
        has_tracks = 1 if tracks_list else 0
        score = (
            1 if cand.album_id == album_id else 0,
            track_hits,
            has_tracks,
            year_match,
            min(nb_tracks, 100),
        )
        if best is None or score > best[0]:
            best = (score, cand)
    return best[1] if best is not None else None


async def remember_library(s: AsyncSession, album: Album) -> CatalogRelease:
    await lock_editions(s)
    external = set(await library_external_refs(s, album.id))
    rows = list(await s.scalars(select(CatalogRelease).where(
        CatalogRelease.album_id == album.id, CatalogRelease.merged_into_id.is_(None),
        CatalogRelease.edition_of_id.is_(None),
    ).order_by(CatalogRelease.id)))
    matched = await find_external_release(s, album.id, external)
    if matched is not None and all(r.id != matched.id for r in rows):
        rows.append(matched)
    if not rows:
        snapshot = await library_album(s, album.id)
        assert snapshot is not None
        row = CatalogRelease(album_id=album.id, album_json=snapshot.model_dump(mode="json"))
        s.add(row)
        await s.flush()
        rows = [row]
    # Prefer an external catalog release over a lib:-only stub as the root.
    ext_ids = set(await s.scalars(select(CatalogReleaseRef.release_id).where(
        CatalogReleaseRef.release_id.in_([r.id for r in rows]),
        ~CatalogReleaseRef.ref.startswith("lib:"),
    ).distinct()))
    rows.sort(key=lambda r: (r.id not in ext_ids, r.id))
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
            if row.id in ext_ids:
                await join_editions(s, row, root)
            else:
                await s.execute(update(CatalogRelease).where(CatalogRelease.merged_into_id == row.id)
                                .values(merged_into_id=root.id))
                await s.execute(update(CatalogReleaseRef).where(CatalogReleaseRef.release_id == row.id)
                                .values(release_id=root.id))
                row.merged_into_id = root.id
                row.album_id = None
    await s.execute(insert(CatalogReleaseRef).on_conflict_do_nothing(), [
        {"ref": ref, "release_id": root.id} for ref in sorted(external | {f"lib:{album.id}"})
    ])
    return root


async def join_editions(s: AsyncSession, source: CatalogRelease, root: CatalogRelease) -> list[int]:
    children = (await editions(s, source))[1:]
    attached = await release_links.links(s, [row.id for row in children])
    moved_ids = [row.id for row in [source, *children]]
    for row in [source, *children]:
        row.edition_of_id = root.id
        if row.id not in attached:
            row.album_id = None
    await s.execute(
        update(CatalogRelease)
        .where(CatalogRelease.merged_into_id.in_(moved_ids))
        .values(merged_into_id=root.id)
    )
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


def _same_title_version_close(
    a: CatalogTrack, b: CatalogTrack, people: Reader, *, max_delta_s: int = 10, allow_diff_isrc: bool = False,
) -> bool:
    """Fallback identity check when encoding/silence padding shifts duration slightly past 5s on the exact same song+version."""
    if not allow_diff_isrc and isrc_conflicts(a.isrc, b.isrc):
        return False
    na, nb = normalize_title(a.title), normalize_title(b.title)
    if not na.text or (na.text != nb.text and (not na.latin or na.latin != nb.latin)):
        return False
    if not same_version(na.version, nb.version):
        return False
    va, vb = versions.track_version(a.title)[1], versions.track_version(b.title)[1]
    if (va or "").casefold() != (vb or "").casefold():
        return False
    if not ((people.credited(a) & people.credited(b)) or normalize_artist(a.artist).latin == normalize_artist(b.artist).latin):
        return False
    return a.duration_s is None or b.duration_s is None or abs(a.duration_s - b.duration_s) <= max_delta_s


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
            (i for i in range(len(catalog_tracks))
             if edition_weight(catalog_tracks[i], lib_tr, people, allow_reissue_isrc=True) > 0),
            key=lambda i: (i not in matched_slots, edition_weight(catalog_tracks[i], lib_tr, people, allow_reissue_isrc=True)),
            default=None,
        )
        if best_i is None:
            best_i = next(
                (i for i, ct in enumerate(catalog_tracks)
                 if _same_title_version_close(ct, lib_tr, people, max_delta_s=10, allow_diff_isrc=True)),
                None,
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
    missing_ids = [row.id for row in included if not ((row.album_json or {}).get("tracks"))]
    hydrated: dict[int, dict[str, object]] = {}
    if missing_ids:
        for rid, snap in (await s.execute(select(CatalogReleaseRef.release_id, CatalogReleaseRef.album_json).where(
            CatalogReleaseRef.release_id.in_(missing_ids),
            CatalogReleaseRef.has_tracks.is_(True),
            CatalogReleaseRef.album_json.is_not(None),
            ~CatalogReleaseRef.ref.startswith("lib:"),
        ).order_by(CatalogReleaseRef.release_id, CatalogReleaseRef.ref))).all():
            if isinstance(snap, dict) and snap.get("tracks"):
                hydrated.setdefault(int(rid), snap)
    snapshots: list[CatalogAlbum] = []
    for row in included:
        base_json = dict(row.album_json or {})
        if not base_json.get("tracks") and row.id in hydrated:
            base_json["tracks"] = hydrated[row.id]["tracks"]
            if base_json.get("nb_tracks") is None:
                base_json["nb_tracks"] = hydrated[row.id].get("nb_tracks")
        snapshots.append(CatalogAlbum.model_validate(base_json))
    albums = await corrections.albums(s, snapshots)
    head, *rest = [album for row, album in zip(included, albums, strict=True) if row.id not in attached]
    library = await library_album(s, rows[0].album_id, with_tracks=False) if rows[0].album_id is not None else None
    records = [record for record in [head, *rest] if record.source != "nd"]

    people = await reader_of(s, [*records, *albums])
    tracks: list[CatalogTrack] = []
    for record in records:
        incoming = list({track.ref: track for track in record.tracks or []}.values())
        matched_pairs = match_edition_tracks(tracks, incoming, people)
        used = set()
        for i, j in matched_pairs:
            used.add(j)
            cur, inc = tracks[i], incoming[j]
            updates: dict[str, object] = {}
            if not cur.isrc and inc.isrc:
                updates["isrc"] = inc.isrc
            if inc.explicit is True and cur.explicit is not True:
                updates["explicit"] = True
            if inc.title != cur.title and inc.title not in cur.alternate_titles:
                updates["alternate_titles"] = list(dict.fromkeys([*cur.alternate_titles, inc.title]))
            if updates:
                tracks[i] = cur.model_copy(update=updates)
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
            match = next(
                (i for i, t in enumerate(ordered)
                 if release_links.recording_weight(t, track, people)
                 or edition_weight(t, track, people, allow_reissue_isrc=True) > 0
                 or _same_title_version_close(t, track, people, max_delta_s=10, allow_diff_isrc=False)),
                None,
            )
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
    raw_refs: dict[str, tuple[int, int | None, int | None]] = {}
    for start in range(0, len(catalog), 500):
        rows = (await s.execute(
            select(CatalogReleaseRef.ref, CatalogRelease.id, CatalogRelease.merged_into_id, CatalogRelease.edition_of_id)
            .join(CatalogRelease)
            .where(CatalogReleaseRef.ref.in_(catalog[start:start + 500]))
        )).all()
        for ref, rid, mid, eid in rows:
            raw_refs[ref] = (rid, mid, eid)
    # Follow any merged_into_id / edition_of_id hops so addresses always point to active roots.
    parents: dict[int, tuple[int | None, int | None]] = {
        rid: (mid, eid) for rid, mid, eid in raw_refs.values()
    }
    frontier = {t for mid, eid in parents.values() for t in (mid, eid) if t is not None and t not in parents}
    while frontier:
        more = (await s.execute(
            select(CatalogRelease.id, CatalogRelease.merged_into_id, CatalogRelease.edition_of_id)
            .where(CatalogRelease.id.in_(frontier))
        )).all()
        for rid, mid, eid in more:
            parents[rid] = (mid, eid)
        frontier = {t for _, mid, eid in more for t in (mid, eid) if t is not None and t not in parents}

    def root_of(rid: int) -> int:
        seen: set[int] = set()
        cur = rid
        while cur not in seen and cur in parents:
            seen.add(cur)
            mid, eid = parents[cur]
            nxt = mid if mid is not None else eid
            if nxt is None:
                break
            cur = nxt
        return cur

    out_refs = {ref: root_of(rid) for ref, (rid, _, _) in raw_refs.items()}
    out_local: dict[int, int] = {}
    for start in range(0, len(local), 500):
        rows = await s.execute(select(CatalogRelease.album_id, CatalogRelease.id).where(
            CatalogRelease.album_id.in_(local[start:start + 500]), CatalogRelease.merged_into_id.is_(None),
            CatalogRelease.edition_of_id.is_(None),
        ).order_by(CatalogRelease.id))
        for aid, rid in rows:
            out_local.setdefault(aid, rid)
    return out_refs, out_local


def _snapshot_meta(raw: CatalogAlbum | dict[str, object] | None) -> tuple[str, str, str, str, int]:
    if isinstance(raw, CatalogAlbum):
        count = raw.nb_tracks or (len(raw.tracks) if raw.tracks else 0)
        return raw.title, raw.artist, raw.record_type, raw.source, count
    if isinstance(raw, dict):
        tracks = raw.get("tracks")
        nb_raw = raw.get("nb_tracks")
        tr_len = len(tracks) if isinstance(tracks, list) else 0
        count = nb_raw if isinstance(nb_raw, int) and nb_raw >= tr_len else tr_len
        return (
            str(raw.get("title") or ""),
            str(raw.get("artist") or ""),
            str(raw.get("record_type") or ""),
            str(raw.get("source") or ""),
            count,
        )
    return "", "", "", "", 0


def _track_title_key(title: str) -> str:
    nt = normalize_title(title)
    return nt.latin or nt.text or " ".join(title.casefold().split())


def _snapshot_tracks_norm(raw: CatalogAlbum | dict[str, object] | None) -> list[str]:
    if isinstance(raw, CatalogAlbum):
        tracks = raw.tracks or []
        if not tracks or (raw.nb_tracks is not None and raw.nb_tracks != len(tracks)):
            return []
        return [_track_title_key(t.title) for t in tracks]
    if isinstance(raw, dict):
        raw_tracks = raw.get("tracks")
        nb_raw = raw.get("nb_tracks")
        if not isinstance(raw_tracks, list) or not raw_tracks:
            return []
        if isinstance(nb_raw, int) and nb_raw != len(raw_tracks):
            return []
        return [_track_title_key(str(t.get("title") or "")) for t in raw_tracks if isinstance(t, dict)]
    return []


def compatible_album_root(
    left: CatalogAlbum | dict[str, object] | None,
    right: CatalogAlbum | dict[str, object] | None,
) -> bool:
    """True when two release snapshots share primary artist, base title, and compatible tracks/metadata."""
    title_a, artist_a, kind_a, _, count_a = _snapshot_meta(left)
    title_b, artist_b, kind_b, _, count_b = _snapshot_meta(right)
    if not (title_a and title_b and artist_a and artist_b):
        return False
    na, nb = normalize_artist(artist_a), normalize_artist(artist_b)
    if not na.text or not nb.text or artist_sim(na, nb) < 0.85:
        return False
    ta = normalize_title(versions.without_expanded(versions.release_title(title_a)))
    tb = normalize_title(versions.without_expanded(versions.release_title(title_b)))
    if not (ta.text and (ta.latin or ta.text) == (tb.latin or tb.text)):
        return False
    la, lb = _snapshot_tracks_norm(left), _snapshot_tracks_norm(right)
    if not la or not lb:
        return kind_a == kind_b and (count_a == count_b or count_a == 0 or count_b == 0)
    ca, cb = Counter(la), Counter(lb)
    matched = sum((ca & cb).values())
    if matched * 5 >= max(len(la), len(lb)) * 4:
        return True
    exp_a, exp_b = versions.expanded(title_a), versions.expanded(title_b)
    return kind_a == kind_b == "album" and exp_a != exp_b and matched == min(len(la), len(lb))


async def _fold_duplicate_album_id_root(
    s: AsyncSession,
    release: CatalogRelease,
    album: CatalogAlbum,
    album_id: int,
) -> CatalogRelease:
    others = list(await s.scalars(select(CatalogRelease).where(
        CatalogRelease.album_id == album_id,
        CatalogRelease.merged_into_id.is_(None),
        CatalogRelease.edition_of_id.is_(None),
        CatalogRelease.id != release.id,
    ).order_by(CatalogRelease.id)))
    if not others:
        return release
    if await s.scalar(select(AlbumSplitDismissal.id).where(any_(AlbumSplitDismissal.album_ids) == album_id).limit(1)) is not None:
        return release
    other_ids = [row.id for row in others]
    all_ids = [release.id, *other_ids]
    blocked: set[int] = set()
    for sid, to_json in (await s.execute(
        select(TidyProposal.subject_id, TidyProposal.to_json).where(
            TidyProposal.kind == "album_edition",
            TidyProposal.state.in_(("rejected", "reverted")),
            TidyProposal.subject_id.in_(all_ids),
        )
    )).all():
        into = (to_json or {}).get("into")
        if sid == release.id and into in other_ids:
            blocked.add(int(into))
        elif into == release.id and sid in other_ids:
            blocked.add(int(sid))
    ref_snaps: dict[int, dict[str, object]] = {}
    need_snap = [row.id for row in others if row.album_json is None or not row.album_json.get("tracks")]
    if need_snap:
        for rid, snap in (await s.execute(
            select(CatalogReleaseRef.release_id, CatalogReleaseRef.album_json).where(
                CatalogReleaseRef.release_id.in_(need_snap),
                CatalogReleaseRef.album_json.is_not(None),
            ).order_by(CatalogReleaseRef.release_id, CatalogReleaseRef.ref)
        )).all():
            if isinstance(snap, dict) and (int(rid) not in ref_snaps or snap.get("tracks")):
                ref_snaps[int(rid)] = snap

    def snap_of(row: CatalogRelease) -> CatalogAlbum | dict[str, object] | None:
        if row.id == release.id:
            return album
        if isinstance(row.album_json, dict) and row.album_json.get("tracks"):
            return row.album_json
        return ref_snaps.get(row.id) or row.album_json

    compatible = [
        row for row in others
        if row.id not in blocked and compatible_album_root(album, snap_of(row))
    ]
    if not compatible:
        return release
    fav_ids = {
        ident for raw_ref in await s.scalars(select(FavoriteSubject.ref).where(
            FavoriteSubject.target_type == "album",
            FavoriteSubject.ref.in_([str(release.id), *(str(r.id) for r in compatible)]),
        ))
        if raw_ref is not None and (ident := numeric_id(raw_ref)) is not None
    }
    pool = [release, *compatible]

    def rank(row: CatalogRelease) -> tuple[bool, bool, int, bool, bool, int]:
        title, _, _, _, count = _snapshot_meta(snap_of(row))
        return (
            row.is_clean_edition,
            versions.expanded(title),
            -count,
            row.id not in fav_ids,
            row.id == release.id,
            row.id,
        )

    winner = min(pool, key=rank)
    winner.album_id = album_id
    for row in pool:
        if row.id != winner.id:
            await join_editions(s, row, winner)
    return winner


async def remember(
    s: AsyncSession, album: CatalogAlbum, external: Iterable[str], album_id: int | None = None,
    *, create: bool = True,
) -> CatalogRelease | None:
    """Register an opened release, or merge already registered addresses of confirmed duplicates."""
    await lock_editions(s)
    external = set(external)
    raw_rows = list(await s.scalars(select(CatalogRelease).join(CatalogReleaseRef).where(
        CatalogReleaseRef.ref.in_(external),
    ).distinct().order_by(CatalogRelease.id)))
    resolved_map: dict[int, CatalogRelease] = {}
    for r in raw_rows:
        active = await _resolve_merged(s, r)
        if active is not None:
            resolved_map[active.id] = active
    rows = sorted(resolved_map.values(), key=lambda r: r.id)
    if album_id is not None:
        # Share the unbound library address when the catalog record is identified.
        # An album assembled manually may contain several otherwise distinct releases.
        local = await s.scalar(select(CatalogRelease).where(
            CatalogRelease.album_id == album_id, CatalogRelease.merged_into_id.is_(None),
            CatalogRelease.edition_of_id.is_(None),
            ~select(CatalogReleaseRef.ref).where(
                CatalogReleaseRef.release_id == CatalogRelease.id,
                ~CatalogReleaseRef.ref.startswith("lib:"),
            ).exists(),
        ).order_by(CatalogRelease.id).limit(1))
        if local and local not in rows:
            rows = [*rows, local]
    if len(rows) > 1:
        ext_release_ids = set(await s.scalars(select(CatalogReleaseRef.release_id).where(
            CatalogReleaseRef.release_id.in_([r.id for r in rows]),
            ~CatalogReleaseRef.ref.startswith("lib:"),
        ).distinct()))
        if ext_release_ids:
            rows = sorted(rows, key=lambda r: (r.id not in ext_release_ids, r.id))
    if not rows and not create:
        return None
    protected = []
    if rows:
        ids = [row.id for row in rows]
        parents = set(await s.scalars(select(CatalogRelease.edition_of_id).where(CatalogRelease.edition_of_id.in_(ids))))
        protected = [row for row in rows if row.edition_of_id is not None or row.id in parents]
        origin = await s.get(CatalogReleaseRef, album.ref)
        if protected:
            # Prefer a child's own parent root if both are present (never retire a parent into its own child);
            # otherwise preserve an already-attached child edition so a separate active root folds cleanly into it.
            child_parents = {row.edition_of_id for row in protected if row.edition_of_id is not None}
            own_parents = [row for row in protected if row.id in child_parents and row.edition_of_id is None]
            attached_children = [row for row in protected if row.edition_of_id is not None]
            pool = own_parents or attached_children or protected
            release = next((row for row in pool if origin and row.id == origin.release_id), pool[0])
        else:
            release = rows[0]
        root_row = await primary(s, release) if release.edition_of_id is not None else release
        chosen_alb = (
            album_id
            if album_id is not None
            else (root_row.album_id or next((r.album_id for r in rows if r.edition_of_id is None and r.album_id), None))
        )
        # Child editions stay protected; active roots with compatible album_id can safely merge (never self-retire root).
        rows = [
            release,
            *(
                row for row in rows
                if row.id not in (release.id, root_row.id)
                and row.edition_of_id is None
                and not (chosen_alb is not None and row.album_id is not None and row.album_id != chosen_alb)
            ),
        ]
    else:
        release = CatalogRelease(album_id=album_id)
        s.add(release)
        await s.flush()
        root_row = release
        chosen_alb = album_id
    if chosen_alb is not None and root_row.album_id is None:
        root_row.album_id = chosen_alb
    elif release.edition_of_id is None and album_id is not None:
        release.album_id = album_id
    if release.album_json is None or (album.tracks is not None and not protected):
        snapshot = album.model_dump(mode="json")
        for track in snapshot["tracks"] or []:
            track.pop("spotify_plays", None)
        release.album_json = snapshot
    retired = [r.id for r in rows[1:]]
    if retired:
        # Merged pointers MUST target an active root (never a child edition) and retired rows never hold album_id.
        root_target = root_row.id
        await s.execute(update(CatalogRelease).where(CatalogRelease.merged_into_id.in_(retired))
                        .values(merged_into_id=root_target))
        await s.execute(update(CatalogRelease).where(CatalogRelease.edition_of_id.in_(retired))
                        .values(edition_of_id=root_target))
        await s.execute(update(CatalogReleaseRef).where(CatalogReleaseRef.release_id.in_(retired))
                        .values(release_id=release.id))
        await s.execute(update(CatalogCleanIsrc).where(CatalogCleanIsrc.release_id.in_(retired))
                        .values(release_id=root_target))
        for row in rows[1:]:
            row.merged_into_id = root_target
            row.album_id = None
    if external:
        await s.execute(insert(CatalogReleaseRef).on_conflict_do_nothing(), [
            {"ref": ref, "release_id": release.id} for ref in external
        ])
    if album.tracks and album.ref and not album.ref.startswith("lib:"):
        ref_row = await s.get(CatalogReleaseRef, album.ref)
        if ref_row is not None and not ref_row.has_tracks:
            ref_row.album_json = kept_snapshot(album, ref_row.album_json)
            ref_row.has_tracks = True
    if release.edition_of_id is None and root_row.id == release.id and album_id is not None:
        await s.flush()
        release = await _fold_duplicate_album_id_root(s, release, album, album_id)
    await s.flush()
    return release


async def opened(s: AsyncSession, album: CatalogAlbum, external: Iterable[str], album_id: int | None) -> CatalogRelease:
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
