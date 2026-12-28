"""Editions of one release: the catalogs' records of the same album shown as one (its editions under it), and
the Hub's own record of which records are one release — joined and parted by the user or by «Наведение порядка»."""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import (
    registry,
    release_links,
    release_records,
)
from app.catalog.models import (
    CATALOG_SERVICES,
    CatalogAlbum,
)
from app.catalog.release_links import Match, bound_tracks, separated
from app.catalog.schemas import AlbumOut, ServiceLinkOut
from app.library import access, catalog_tracks, editor, tracks
from app.library.files import mains
from app.library.importer import ImportSpec, find_album, get_or_create_album
from app.library.layout import lock_library
from app.library.owned import annotate_albums
from app.matching.normalize import isrc_conflicts
from app.models.accounts import User
from app.models.catalog import CatalogRelease, CatalogReleaseTrackLink
from app.models.library import Album, Track, TrackCatalogRef


def edition_links(refs: list[str]) -> list[ServiceLinkOut]:
    return [ServiceLinkOut(service=CATALOG_SERVICES[source], url=release_records.ALBUM_URLS[source].format(ident))
            for ref in dict.fromkeys(refs) if (source := ref.partition(":")[0]) in release_records.ALBUM_URLS
            and (ident := ref.partition(":")[2])]


def edition_out(out: AlbumOut, root: CatalogRelease, refs: list[str], count: int) -> AlbumOut:
    out.release_id = root.id
    out.library_album_id = root.album_id
    out.edition_count = count
    out.links = edition_links(refs)
    out.found_in = edition_sources(refs)
    return out


def edition_sources(refs: list[str]) -> list[str]:
    return list(dict.fromkeys(CATALOG_SERVICES[source] for ref in refs
                              if (source := ref.partition(":")[0]) in CATALOG_SERVICES))


async def _lightweight_edition_card(
    s: AsyncSession,
    root: CatalogRelease,
    children: list[CatalogRelease],
    attached: dict[int, dict],
) -> CatalogAlbum:
    """Build a collapsed edition card header without running track-level `combined_edition()`."""
    head = release_links.edition_snapshot(root)
    rest = [
        release_links.edition_snapshot(row)
        for row in children
        if not row.is_clean_edition and row.id not in attached and row.album_json is not None
    ]
    library = await registry.library_album(s, root.album_id, with_tracks=False) if root.album_id is not None else None
    nb_tracks = max(
        (a.nb_tracks or (len(a.tracks) if a.tracks else 0) for a in (head, *rest)),
        default=head.nb_tracks or 0,
    ) or head.nb_tracks
    return head.model_copy(update={
        "title": library.title if library else head.title,
        "cover_url": (library.cover_url if library else None) or head.cover_url,
        "alternate_titles": list(dict.fromkeys([*head.alternate_titles, *(a.title for a in rest)])),
        "tracks": None,
        "nb_tracks": nb_tracks,
    })


def _collapse_same_library_album(albums: list[AlbumOut]) -> list[AlbumOut]:
    """Ensure one library `Album` never renders as two cards even before DB edition folding runs."""
    grouped: dict[int, list[tuple[int, AlbumOut]]] = {}
    for idx, album in enumerate(albums):
        if album.library_album_id is not None:
            grouped.setdefault(album.library_album_id, []).append((idx, album))
    if not any(len(items) > 1 for items in grouped.values()):
        return albums
    merged_at: dict[int, AlbumOut] = {}
    skip_idx: set[int] = set()
    for items in grouped.values():
        if len(items) < 2:
            continue
        _, winner = min(
            items,
            key=lambda pair: (
                pair[1].source == "nd",
                -(len(pair[1].tracks) if pair[1].tracks is not None else (pair[1].nb_tracks or 0)),
                -(pair[1].nb_tracks or 0),
                pair[1].catalog_unlisted,
                -len(pair[1].found_in),
                -pair[1].edition_count,
                pair[0],
            ),
        )
        found_in = list(dict.fromkeys(src for _, item in items for src in item.found_in))
        links = list({(lnk.service, lnk.url): lnk for _, item in items for lnk in item.links}.values())
        distinct_refs = {item.release_id or item.ref for _, item in items}
        edition_count = max(max(item.edition_count for _, item in items), len(distinct_refs))
        first_idx = items[0][0]
        merged_at[first_idx] = winner.model_copy(update={
            "found_in": found_in,
            "links": links,
            "edition_count": edition_count,
            "catalog_unlisted": all(item.catalog_unlisted for _, item in items),
        })
        for idx, _ in items[1:]:
            skip_idx.add(idx)
    return [merged_at.get(idx, album) for idx, album in enumerate(albums) if idx not in skip_idx]


async def collapse_editions(s: AsyncSession, albums: list[AlbumOut], user_id: int) -> list[AlbumOut]:
    ids = {album.release_id for album in albums if album.release_id is not None}
    if not ids:
        return _collapse_same_library_album(albums)
    children = list(await s.scalars(select(CatalogRelease).where(
        CatalogRelease.edition_of_id.in_(ids),
    ).order_by(CatalogRelease.id)))
    if not children:
        return _collapse_same_library_album(albums)
    members: dict[int, list[CatalogRelease]] = {}
    for row in children:
        members.setdefault(row.edition_of_id, []).append(row)
    roots = list(await s.scalars(select(CatalogRelease).where(CatalogRelease.id.in_(members))))
    refs = await registry.edition_refs(s, [row.id for row in [*roots, *children]])
    attached = await release_links.links(s, [row.id for row in children])
    with_tracks = {album.release_id for album in albums if album.tracks is not None}
    combined = []
    for root in roots:
        if root.id in with_tracks:
            group = [root, *members[root.id]]
            album = await registry.combined_edition(s, group)
        else:
            album = await _lightweight_edition_card(s, root, members[root.id], attached)
        combined.append(album)
    annotated = await annotate_albums(s, combined, user_id)
    cards = {
        root.id: edition_out(
            out,
            root,
            [ref for row in (root, *members[root.id]) if row.id not in attached and not row.is_clean_edition
             for ref in refs.get(row.id, [])],
            1 + sum(1 for row in members[root.id] if not row.is_clean_edition),
        )
        for root, out in zip(roots, annotated, strict=True)
    }
    active = {album.release_id for album in albums if not album.catalog_unlisted}
    extra_found: dict[int, list[str]] = {}
    for album in albums:
        if album.release_id in cards and album.found_in:
            extra_found.setdefault(album.release_id, []).extend(album.found_in)
    for ident, card in cards.items():
        card.catalog_unlisted = ident not in active
        if extras := extra_found.get(ident):
            card.found_in = list(dict.fromkeys([*card.found_in, *extras]))
    out = []
    seen = set()
    for album in albums:
        if album.release_id in cards:
            if album.release_id not in seen:
                out.append(cards[album.release_id])
                seen.add(album.release_id)
        else:
            out.append(album)
    return _collapse_same_library_album(out)


async def registered_edition(s: AsyncSession, ref: str, user_id: int) -> CatalogRelease:
    album, _, row, refs = await release_records.release_record(s, ref)
    if row and len(await registry.editions(s, row)) > 1:
        return row
    library_id = row.album_id if row and row.album_id else (await annotate_albums(s, [album], user_id))[0].library_album_id
    return await registry.opened(s, album, refs, library_id)


async def merge_release_editions(s: AsyncSession, user: User, target_id: int, source_id: int, *,
                                 require_confirmed_attachment: bool = False) -> tuple[int, dict]:
    await lock_library(s)
    await registry.lock_editions(s)
    target = await registry.primary(s, await s.get_one(CatalogRelease, target_id, populate_existing=True))
    selected = await s.get_one(CatalogRelease, source_id, populate_existing=True)
    if selected.edition_of_id is not None and selected.edition_of_id != target.id and await release_links.links(s, [selected.id]):
        raise HTTPException(422, "Этот релиз уже связан с другим альбомом")
    source = await registry.primary(s, selected)
    if target.id == source.id:
        return target.id, {}
    if ((target.album_json or {}).get("record_type") == "album"
            and (source.album_json or {}).get("record_type") in release_links.SHORT_RELEASES):
        if target.album_id is not None:
            await access.need_own_album(s, user, target.album_id)
        children = await registry.editions(s, source)
        primary = await registry.combined_edition(s, await registry.editions(s, target), include_attached=False)
        primary = (await registry.with_copy_codes(s, {target.id: primary}))[target.id]
        if not (pairs := await release_links.match_editions(s, primary, children)):
            raise HTTPException(422, "Не у всех треков сингла есть подтверждённая связь с этим альбомом")
        if require_confirmed_attachment and not (await release_links.attachment_evidence(s, primary, children, pairs)).confirmed:
            raise HTTPException(422, "Записи релиза больше не подтверждены для автоматической привязки")
        for row in children:
            if row.album_id is not None:
                await access.need_own_album(s, user, row.album_id)
        prev_links: list[dict[str, object]] = []
        for row, matches in zip(children, pairs, strict=True):
            try:
                prev_links.extend(await store(s, row.id, matches))
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
        moved_ids = [row.id for row in children]
        for row in children:
            row.edition_of_id = target.id
        if moved_ids:
            await s.execute(
                update(CatalogRelease)
                .where(CatalogRelease.merged_into_id.in_(moved_ids))
                .values(merged_into_id=target.id)
            )
        await s.flush()
        return target.id, {
            "source": source.id,
            "target": target.id,
            "children": [row.id for row in children[1:]],
            "source_album_id": source.album_id,
            "attached": True,
            "prev_links": prev_links,
        }
    if require_confirmed_attachment:
        raise HTTPException(422, "Автоматическая привязка требует сингл или EP и основной альбом")
    target_album = await access.need_own_album(s, user, target.album_id) if target.album_id is not None else None
    source_album = await access.need_own_album(s, user, source.album_id) if source.album_id is not None else None
    if source_album and target_album is None:
        target_album = await get_or_create_album(s, release_spec(release_links.edition_snapshot(target), user))
        target.album_id = target_album.id
    if source_album and target_album and source_album.id != target_album.id:
        record = await editor.join_albums(s, source_album, target_album)
        _, local = await registry.addresses(s, (), [target_album.id])
        return local[target_album.id], {"library": record, "album_id": target_album.id}
    old_album_id = source.album_id
    children = await registry.join_editions(s, source, target)
    return target.id, {"source": source.id, "target": target.id, "children": children, "source_album_id": old_album_id}


async def part_release_editions(s: AsyncSession, user: User, undo: dict) -> bool:
    await lock_library(s)
    await registry.lock_editions(s)
    if record := undo.get("library"):
        expected = record["editions"]
        row = await s.get(CatalogRelease, expected["source"], populate_existing=True)
        if row is None or row.edition_of_id != expected["target"]:
            raise ValueError("Слияние уже изменилось")
        target = await access.need_own_album(s, user, undo["album_id"])
        await editor.part_albums(s, target, record)
        return True
    target = await s.get(CatalogRelease, undo["target"], populate_existing=True)
    source = await s.get(CatalogRelease, undo["source"], populate_existing=True)
    if not target or not source or source.edition_of_id != target.id:
        raise ValueError("Слияние уже изменилось")
    if target.album_id is not None:
        await access.need_own_album(s, user, target.album_id)
    if undo["source_album_id"] is not None:
        await access.need_own_album(s, user, undo["source_album_id"])
    if undo.get("attached"):
        await s.execute(delete(CatalogReleaseTrackLink).where(
            CatalogReleaseTrackLink.release_id.in_([source.id, *undo["children"]]),
        ))
        await s.flush()
        for saved in undo.get("prev_links") or []:
            if isinstance(saved, dict) and saved.get("release_id") and saved.get("track_ref"):
                s.add(CatalogReleaseTrackLink(
                    release_id=int(saved["release_id"]),
                    track_ref=str(saved["track_ref"]),
                    album_track_ref=str(saved["album_track_ref"]),
                    relation=str(saved["relation"]),
                    label=str(saved["label"]) if saved.get("label") is not None else None,
                ))
    source.edition_of_id, source.album_id = None, undo["source_album_id"]
    await s.execute(update(CatalogRelease).where(
        CatalogRelease.id.in_(undo["children"]), CatalogRelease.edition_of_id == target.id,
    ).values(edition_of_id=source.id))
    return False


async def editable_release(s: AsyncSession, ref: str) -> tuple[CatalogAlbum, Album | None]:
    release, group, registered, _ = await release_records.release_record(s, ref, credited=False)
    if registered and registered.album_id is not None:
        return release, await s.get(Album, registered.album_id)
    if release.ref.startswith("lib:"):
        return release, await s.get(Album, int(release.id))
    records = group or [release]
    local = await find_album(
        s, title=release.title, album_artist=release.artist,
        deezer_album_id=release.id if release.source == "dz" else None,
        upc=release.upc, year=release.year or (release.release_date.year if release.release_date else None),
        catalog_refs=tuple(a.ref for a in records), track_refs=tuple(t.ref for a in records for t in a.tracks or []),
    )
    return release, local


def release_spec(release: CatalogAlbum, user: User) -> ImportSpec:
    return ImportSpec(
        title=release.title, artist=release.artist, album=release.title, album_artist=release.artist,
        catalog_album_ref=release.ref, year=release.year, release_date=release.release_date,
        deezer_album_id=release.id if release.source == "dz" else None,
        release_type={"compile": "compilation"}.get(release.record_type, release.record_type),
        genre=release.genre, upc=release.upc, added_by=user.id,
    )


_VERSION_DURATION_TOLERANCE_S = 5


async def _existing_version_track(s: AsyncSession, original: Track, pair: Match) -> Track | None:
    """Reuse an already-linked catalog version track of `original` when another platform brings the same recording."""
    if not pair.label:
        return None
    original_refs = {r for r in (original.ref, f"lib:{original.id}", pair.album_track.ref) if r}
    original_refs.update(await s.scalars(select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id == original.id)))
    cand_ids = list(await s.scalars(
        select(Track.id)
        .join(TrackCatalogRef, TrackCatalogRef.track_id == Track.id)
        .join(CatalogReleaseTrackLink, CatalogReleaseTrackLink.track_ref == TrackCatalogRef.ref)
        .where(
            CatalogReleaseTrackLink.relation == "version",
            CatalogReleaseTrackLink.album_track_ref.in_(original_refs),
            func.lower(CatalogReleaseTrackLink.label) == pair.label.lower(),
            Track.id != original.id,
        )
        .distinct()
    ))
    candidates = list(await s.scalars(select(Track).where(Track.id.in_(cand_ids)))) if cand_ids else []
    if not candidates:
        return None
    files = await mains(s, [t.id for t in candidates])
    candidates.sort(key=lambda t: (t.id not in files, not bool(t.isrc), t.id))
    for cand in candidates:
        if isrc_conflicts(pair.track.isrc, cand.isrc):
            continue
        if pair.track.duration_s and cand.duration_s and abs(pair.track.duration_s - cand.duration_s) > _VERSION_DURATION_TOLERANCE_S:
            continue
        if await separated(s, original, cand):
            continue
        return cand
    return None


async def store(s: AsyncSession, release_id: int, pairs: list[Match]) -> list[dict[str, object]]:
    bound = await bound_tracks(s, pairs)
    existing = {
        row.track_ref: row
        for row in await s.scalars(
            select(CatalogReleaseTrackLink).where(CatalogReleaseTrackLink.release_id == release_id)
        )
    }
    prev_snapshot: list[dict[str, object]] = [
        {
            "release_id": row.release_id,
            "track_ref": row.track_ref,
            "album_track_ref": row.album_track_ref,
            "relation": row.relation,
            "label": row.label,
        }
        for row in existing.values()
    ]
    for pair in pairs:
        original, version = bound.get(pair.album_track.ref), bound.get(pair.track.ref)
        if pair.label:
            original = original or await catalog_tracks.of_catalog(s, pair.album_track)
            if version is None:
                version = await _existing_version_track(s, original, pair)
            version = version or await catalog_tracks.of_catalog(s, pair.track, exclude_id=original.id)
            if original.id == version.id:
                raise ValueError("У этих версий в Хабе один трек. Сначала проверьте его записи")
            if pair.track.isrc and not version.isrc:
                version.isrc = pair.track.isrc.upper()
            await tracks.bind_refs(s, original, [pair.album_track.ref])
            await tracks.bind_refs(s, version, [pair.track.ref])
        if await separated(s, original, version):
            raise ValueError("Эти записи уже определены как отдельные песни")
        rel_kind = "version" if pair.label else "same"
        if prev := existing.get(pair.track.ref):
            prev.album_track_ref = pair.album_track.ref
            prev.relation = rel_kind
            prev.label = pair.label
        else:
            row = CatalogReleaseTrackLink(
                release_id=release_id,
                track_ref=pair.track.ref,
                album_track_ref=pair.album_track.ref,
                relation=rel_kind,
                label=pair.label,
            )
            s.add(row)
            existing[pair.track.ref] = row
    await s.flush()
    return prev_snapshot
