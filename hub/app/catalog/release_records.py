"""A release as the catalogs have it: its record (a catalog's, kept by the Hub once seen), its links to the
services that have it, and whether two records are one release."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import (
    lookup,
    merged_records,
    registry,
    release_links,
    release_matches,
)
from app.catalog.asking import SourceProgress, ref_parts, tracked
from app.catalog.models import (
    CATALOG_SERVICES,
    CatalogAlbum,
    CatalogNotFound,
    CatalogTrack,
    SearchResults,
    numeric_id,
)
from app.catalog.schemas import ServiceLinkOut
from app.catalog.yandex import split_suffix
from app.errors import EXTERNAL_ERRORS, http_error
from app.library import artists
from app.matching import versions
from app.matching.normalize import normalize_title
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.library import Track
from app.services import svc


def album_sources(group: list[CatalogAlbum]) -> list[str]:
    return list(dict.fromkeys(CATALOG_SERVICES[a.source] for a in group if a.source in CATALOG_SERVICES))


ALBUM_URLS = {"dz": "https://www.deezer.com/album/{}", "ym": "https://music.yandex.ru/album/{}",
              "sp": "https://open.spotify.com/album/{}", "am": "https://music.apple.com/us/album/{}"}


TWIN_WAIT_S = 4.0  # a release's page does not wait longer for the other catalog


def release_title_key(title: str) -> str:
    """Canonical script-folded release title key for grouping and matching."""
    base, suffix = split_suffix(title)
    cleaned = base if suffix.lstrip(" ([–-").casefold().startswith(("prod. ", "prod by ")) else title
    nt = normalize_title(versions.release_title(cleaned))
    return nt.latin or artists.fold(nt.text) or artists.fold(cleaned)


def same_release(a: CatalogAlbum, b: CatalogAlbum, *, linked_profiles: bool = False) -> bool:
    """Recognize the same catalog title when neither provider gives conflicting edition metadata."""

    def year(x: CatalogAlbum) -> int | None:
        return x.release_date.year if x.release_date else x.year

    if a.ref == b.ref or (a.source == b.source and (not a.artist_ref or a.artist_ref == b.artist_ref)):
        return False
    if not release_matches.compatible(a, b, linked_profiles=linked_profiles):
        return False
    ta, tb = release_title_key(a.title), release_title_key(b.title)
    if not ta or ta != tb:
        return False
    if not linked_profiles and not {artists.key(n) for n in [a.artist, *a.artists]} & {artists.key(n) for n in [b.artist, *b.artists]}:
        return False
    if year(a) and year(b) and year(a) == year(b):
        return True
    return bool(a.nb_tracks and a.nb_tracks == b.nb_tracks)


async def album_links(a: CatalogAlbum, progress: SourceProgress | None = None) -> list[ServiceLinkOut]:
    """Where the release can be opened: in the catalog its record is of, and in the other one where that has the
    same release (`same_release`) — asked by the artist and the name. The other catalog away, or slow: its own only."""
    links = [ServiceLinkOut(service=CATALOG_SERVICES[a.source], url=ALBUM_URLS[a.source].format(a.id))] if a.source in ALBUM_URLS else []
    if a.nb_tracks is None and a.tracks:
        a = a.model_copy(update={"nb_tracks": len(a.tracks)})

    title = split_suffix(a.title)[0]
    q = f"{a.artist} {title}"

    async def twins() -> list[CatalogAlbum]:
        asks = {}
        if a.source != "ym" and svc.yandex is not None:
            asks["ym"] = svc.yandex.search(q)
        if a.source != "dz" and svc.deezer is not None:
            asks["dz"] = svc.deezer.search(q, kinds=("album",), limit=8)
        if a.source != "sp" and svc.spotify is not None:
            asks["sp"] = svc.spotify.search(q, kinds=("album",), limit=8)
        if a.source != "am" and svc.apple is not None:
            asks["am"] = svc.apple.search(q, kinds=("album",), limit=8)

        async def match(ask: Awaitable[SearchResults]) -> CatalogAlbum | None:
            result = await asyncio.wait_for(ask, TWIN_WAIT_S)
            return next((b for b in result.albums if same_release(a, b)), None)

        results = await asyncio.gather(*(tracked(progress, src, match(ask)) for src, ask in asks.items()),
                                       return_exceptions=True)
        return [result for result in results if isinstance(result, CatalogAlbum)]

    for other in await twins():
        links.append(ServiceLinkOut(service=CATALOG_SERVICES[other.source], url=ALBUM_URLS[other.source].format(other.id)))
    return links


async def get_album(ref: str, *, credited: bool = False) -> CatalogAlbum:
    """`credited`: with everyone credited on each track (an album's own page; costs a request a track, once)."""
    src, id_ = ref_parts(ref)
    try:
        return await svc.album(f"{src}:{id_}", credited=credited)
    except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:
        raise http_error(e, src, "Альбом не найден") from e


async def release_record(
    s: AsyncSession, ref: str, *, credited: bool = True, progress: SourceProgress | None = None,
) -> tuple[CatalogAlbum, list[CatalogAlbum], CatalogRelease | None, list[str]]:
    ident = numeric_id(ref)
    local_id = numeric_id(ref[4:]) if ref.startswith("lib:") else None
    if local_id is not None:
        _, local = await registry.addresses(s, (), [local_id])
        row = await registry.by_address(s, str(local[local_id]) if local_id in local else ref)
    else:
        row = await registry.by_address(s, ref)
    if ident is not None and row is None:
        raise HTTPException(404, "Альбом не найден")
    if row:
        row = await registry.primary(s, row)
    aid = row.album_id if row and row.album_id is not None else local_id
    external = await registry.refs(s, row.id) if row else ([ref] if local_id is None else [])
    if aid is not None and not any(not r.startswith("lib:") for r in external):
        local_ext = await registry.library_external_refs(s, aid)
        matched = await registry.find_external_release(s, aid, local_ext)
        if matched is not None:
            row = await registry.primary(s, matched)
            external = list(dict.fromkeys([*(await registry.refs(s, row.id)), *local_ext]))
        elif local_ext:
            external = list(dict.fromkeys([*local_ext, *external]))
    if row:
        members = await registry.editions(s, row)
        if len(members) > 1:
            refs = await registry.edition_refs(s, [member.id for member in members])
            attached = await release_links.links(s, [member.id for member in members[1:]])
            return (await registry.combined_edition(s, members),
                    [release_links.edition_snapshot(member) for member in members], row,
                    [ref for member in members if member.id not in attached for ref in refs.get(member.id, [])])
    saved = CatalogAlbum.model_validate(row.album_json) if row and row.album_json else None
    if row and (saved is None or saved.tracks is None):
        stored = list(await s.scalars(select(CatalogReleaseRef.album_json).where(
            CatalogReleaseRef.release_id == row.id, CatalogReleaseRef.album_json.is_not(None),
        ).order_by(CatalogReleaseRef.ref)))
        if stored:
            saved = CatalogAlbum.model_validate(max(stored, key=lambda a: len(a.get("tracks") or [])))
    matches = await release_matches.groups_for(s, external)
    group = next((matches[r] for r in external if r in matches), [])
    known = saved or (release_matches.combined(group) if group else None)
    tries = list(dict.fromkeys([*(a.ref for a in group), *external]))
    error = None
    for source_ref in tries:
        if not lookup.source_available(source_ref) and not (source_ref.startswith("hm:") and svc.hitmoz_catalog is not None):
            continue
        try:
            ask = get_album(source_ref, credited=credited)
            if known or len(tries) > 1:
                ask = asyncio.wait_for(ask, TWIN_WAIT_S)
            live = await tracked(progress, source_ref.partition(":")[0], ask)
        except HTTPException as exc:
            error = exc
            continue
        except TimeoutError:
            error = HTTPException(502, "Каталог недоступен")
            continue
        if not known:
            return live, group, row, tries
        alternatives = {track.ref: [track] for track in known.tracks or []}
        if group:
            alternatives.update((track.ref, tracks) for tracks in release_matches.track_groups(group) for track in tracks)
        title, others = merged_records.readable(live.title, [
            known.title, *known.alternate_titles, *(a.title for a in group),
        ])

        def one(t: CatalogTrack, alternatives: dict[str, list[CatalogTrack]] = alternatives) -> CatalogTrack:
            name, names = merged_records.readable(t.title, [
                *t.alternate_titles, *(n for m in alternatives.get(t.ref, []) for n in [m.title, *m.alternate_titles]),
            ])
            return merged_records.combined_track([t, *(m for m in alternatives.get(t.ref, []) if m.ref != t.ref)]) \
                .model_copy(update={"title": name, "alternate_titles": names})

        live = live.model_copy(update={
            "title": title,
            "alternate_titles": others,
            "tracks": [one(t) for t in live.tracks] if live.tracks is not None else (
                           known.tracks if known.ref == live.ref else None
                       ),
        })
        return live, group, row, tries
    if known and known.source != "nd":
        return known, group, row, tries
    aid = row.album_id if row and row.album_id is not None else local_id
    if aid is None and external:
        album_ids = list(await s.scalars(select(Track.album_id).where(
            Track.catalog["album_ref"].as_string().in_(external), Track.album_id.is_not(None),
        ).distinct().limit(2)))
        if len(album_ids) == 1:
            aid = album_ids[0]
    if aid is not None and (library := await registry.library_album(s, aid)) is not None:
        return library, group, row, tries
    if known:
        return known, group, row, tries
    raise error or HTTPException(404, "Альбом не найден")
