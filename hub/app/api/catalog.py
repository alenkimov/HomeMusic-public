"""Spotify-like artist and album pages with library ownership (FR-4)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import covers
from app.api.library import _after_edit, read_cover_upload, save_album_cover
from app.api.progress import EmitProgress, SourceProgress, SourceState, progress_stream
from app.api.schemas import (
    AlbumEditionIn,
    AlbumEditionOut,
    AlbumOut,
    ArtistPageOut,
    ArtistSourceOut,
    DiscographyOut,
    LibAlbumOut,
    NamesakeIn,
    NamesakeOut,
    ServiceLinkOut,
)
from app.auth import current_user
from app.catalog import (
    banners,
    discographies,
    lookup,
    namesakes,
    popular,
    profiles,
    registry,
    release_links,
    release_matches,
)
from app.catalog.cache import cache_get, cache_set
from app.catalog.identity import edition_pairs, matched_track
from app.catalog.models import (
    CATALOG_SERVICES,
    ArtistPage,
    CatalogAlbum,
    CatalogArtist,
    CatalogTrack,
    SearchResults,
    split_ref,
)
from app.catalog.yandex import split_suffix
from app.db import get_session, session_scope
from app.errors import http_error
from app.jobs.queue import notify
from app.library import access, editor, tagger
from app.library.artwork import album_cover_url
from app.library.importer import ImportSpec, find_album, get_or_create_album, lock_library
from app.library.owned import annotate_albums, annotate_tracks
from app.models import (
    Album,
    AlbumArtist,
    Artist,
    ArtistRef,
    CatalogRelease,
    CatalogReleaseRef,
    Track,
    TrackArtist,
    User,
    utcnow,
)
from app.schema import Schema
from app.services import svc

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/catalog", tags=["catalog"])
_artist_registration = asyncio.Lock()
COVER_CATALOGS = {"dz", "ym", "sp", "hm"}
TRACK_COVER_TTL_S = 30 * 86400


def _availability(result: object) -> SourceState:
    return "ready" if result else "empty"


async def _tracked[T](progress: SourceProgress | None, source: str, work: Awaitable[T],
                      outcome: Callable[[T], SourceState] = _availability) -> T:
    if progress is None:
        return await work
    return await progress.follow(CATALOG_SERVICES.get(source, source), work, outcome)


def _split(ref: str) -> tuple[str, str]:
    try:
        return split_ref(ref)
    except ValueError as e:
        raise HTTPException(400, "Неверная ссылка на каталог") from e


async def get_artist_page(ref: str) -> ArtistPage:
    src, id_ = _split(ref)
    try:
        return await svc.artist_page(f"{src}:{id_}")
    except Exception as e:
        raise http_error(e, src, "Исполнитель не найден") from e


async def _tie_yandex(s: AsyncSession, who: Any, page: ArtistPage, progress: SourceProgress | None = None) -> None:
    """The artist Yandex knows by the same name, with music in common, is the same artist: their record there is
    tied to them — once; from then on the record itself says who it is, and their page is drawn of it too. A
    namesake has the name and none of the music: nobody is tied."""
    from app.library import artists

    if svc.yandex is None or page.artist.source == "ym" or any(r.startswith("ym:") for r in await artists.profiles(s, who.id)):
        return
    try:
        found = await _tracked(progress, "ym", svc.yandex.find_artist(who.name))
        if found is None or await artists.by_ref(s, found.ref) is not None:
            return
        theirs = await _tracked(progress, "ym", svc.yandex.get_artist(found.id))
    except Exception as e:  # Yandex is away: the page is the other catalogs' for now
        log.info("artist %s: Yandex not asked: %r", page.artist.ref, e)
        return
    def names(p: ArtistPage) -> set[str]:  # without what is written after a name («… (prod. by …)»)
        return {artists.fold(split_suffix(x.title)[0]) for x in [*p.albums, *p.top_tracks]}

    if names(page) & names(theirs):
        await artists.tie_profile(s, who.id, found.ref)


def _same_artist(a: ArtistPage, b: ArtistPage) -> bool:
    from app.library.artists import fold

    def titles(rows: list) -> set[str]:
        return {fold(x.title) for x in rows} - {""}

    tracks = titles(a.top_tracks) & titles(b.top_tracks)
    releases = titles(a.albums) & titles(b.albums)
    return len(tracks) >= 2 or len(releases) >= 2 or bool(tracks and releases and len(tracks | releases) >= 2)


async def spotify_profile(page: ArtistPage, progress: SourceProgress | None = None) -> ArtistPage | None:
    from app.library.artists import fold

    if svc.spotify is None:
        return None
    try:
        async with asyncio.timeout(8):
            matches = await _tracked(progress, "sp", svc.spotify.search(page.artist.name, kinds=("artist",), limit=5),
                                     lambda result: _availability(result.artists))
            candidates = [a for a in matches.artists if fold(a.name) == fold(page.artist.name)][:3]
            found = await asyncio.gather(*(_tracked(progress, "sp", svc.spotify.artist_page(a.id)) for a in candidates),
                                         return_exceptions=True)
    except Exception as error:
        log.info("Spotify artist match for %s unavailable: %r", page.artist.ref, error)
        return None
    matched = [p for p in found if isinstance(p, ArtistPage) and _same_artist(page, p)]
    return matched[0] if len(matched) == 1 else None


async def _profile_holder(s: AsyncSession, page: ArtistPage, progress: SourceProgress | None = None) -> tuple[Any, bool]:
    from app.library import artists

    who = await artists.holder(s, page.artist.name)
    if who is None:
        return None, True
    refs = await artists.profiles(s, who.id)
    for ref in refs:
        if ref.startswith(f"{page.artist.source}:"):
            continue
        try:
            other = await _tracked(progress, ref.partition(":")[0], asyncio.wait_for(svc.artist_page(ref), 5))
        except Exception:
            row = await s.get(ArtistRef, ref)
            try:
                other = ArtistPage.model_validate(row.page_json) if row and row.page_json else None
            except ValidationError:
                other = None
        if other and _same_artist(page, other):
            return who, False
    return None, not refs


async def _tie_deezer(s: AsyncSession, who: Any, page: ArtistPage, progress: SourceProgress | None = None) -> None:
    """Find the Deezer profile when a Spotify page has room for fallback tracks."""
    from app.library import artists

    if svc.deezer is None or any(r.startswith("dz:") for r in await artists.profiles(s, who.id)):
        return
    try:
        async with asyncio.timeout(8):
            found = await _tracked(progress, "dz", svc.deezer.search(page.artist.name, kinds=("artist",), limit=5),
                                   lambda result: _availability(result.artists))
            known = await artists.spellings(s, who.id) | {artists.key(page.artist.name)}
            candidates = [a for a in found.artists if artists.key(a.name) in known  # any name of theirs here
                          and await artists.by_ref(s, a.ref) is None]
            pages = await asyncio.gather(*(_tracked(progress, "dz", get_artist_page(a.ref)) for a in candidates),
                                         return_exceptions=True)
            matches = [other for other in pages if isinstance(other, ArtistPage) and _same_artist(page, other)]
            if len(matches) == 1:
                await artists.tie_profile(s, who.id, matches[0].artist.ref)
    except Exception as e:
        log.info("Artist %s: Deezer search failed: %r", page.artist.ref, e)


async def whole_artist(s: AsyncSession, ref: str, *, include_sources: bool = True,
                       progress: SourceProgress | None = None, tie: bool = True,
                       observed: set[str] | None = None,
                       ) -> tuple[CatalogArtist, list[str], list[ArtistSourceOut], list[ArtistPage]]:
    """The artist a record of the catalog is of, as one page: a catalog may keep several records of one artist (old
    releases under one spelling, new under another), and the Hub knows which are theirs (app/library/artists.py).
    Returns the artist, record references, service links and the individual catalog pages.

    `tie`: the artist's records in the catalogs that have none of theirs yet are looked for (by the name, checked by
    the music) and tied to them. Without it the page is of the records known: an artist's first page does not wait
    for that search — the warming (`app.artist_pages`) does it right after."""
    from app.library import artists

    ident = registry.numeric_id(ref)
    who = await artists.by_id(s, ident) if ident is not None else await artists.by_ref(s, ref)
    live: dict[str, ArtistPage] = {}

    def page_state(page: ArtistPage) -> SourceState:
        return "ready" if include_sources else _availability(page.albums)

    if who is None:
        if ident is not None:
            raise HTTPException(404, "Исполнитель не найден")
        source, _ = _split(ref)
        page = await _tracked(progress, source, get_artist_page(ref), page_state)
        live[ref] = page
        match, allow_name_match = await _profile_holder(s, page, progress)
        async with _artist_registration:
            if match is not None:
                await artists.tie_profile(s, match.id, ref)
            who = await artists.who(s, page.artist.name, ref, "catalog", allow_name_match=allow_name_match)
            await s.commit()
        if who is None:
            raise HTTPException(404, "Исполнитель не найден")

    async def other(r: str) -> ArtistPage | None:
        try:
            return await _tracked(progress, r.partition(":")[0], get_artist_page(r), page_state)
        except HTTPException as e:
            log.info("artist %s: the record %s is not read: %s", who.id, r, e.detail)
            return None

    async def read_profiles() -> None:
        refs = [r for r in await artists.profiles(s, who.id) if r not in live and r not in attempted
                and (lookup.source_available(r) or (r.startswith("hm:") and svc.hitmoz_catalog is not None))]
        attempted.update(refs)
        live.update((p.artist.ref, p) for p in await asyncio.gather(*(other(r) for r in refs)) if p is not None)

    attempted: set[str] = set()
    await read_profiles()
    order = {"sp": 3, "dz": 2, "ym": 1}

    def priority(p: ArtistPage) -> tuple[int, int]:
        return order.get(p.artist.source, 2), p.artist.nb_fans or 0

    page = max(live.values(), key=priority, default=None)
    if page is not None and tie:
        await _tie_yandex(s, who, page, progress)
        if page.artist.source != "dz":
            await _tie_deezer(s, who, page, progress)
        await s.commit()
        if not any(r.startswith("sp:") for r in await artists.profiles(s, who.id)):
            if spotify := await spotify_profile(page, progress):
                await artists.tie_profile(s, who.id, spotify.artist.ref)
                await s.commit()
    if tie:
        await read_profiles()
    if observed is not None:
        observed.update(live)
    rows = list(await s.scalars(select(ArtistRef).where(ArtistRef.artist_id == who.id)
                                .order_by(ArtistRef.tied_at, ArtistRef.ref)))
    saved = []
    for row in rows:
        if current := live.get(row.ref):
            data = current.model_dump(mode="json")
            if row.page_json != data:
                row.page_json = data
        elif row.page_json:
            try:
                saved.append(ArtistPage.model_validate(row.page_json))
            except ValidationError:
                log.warning("Invalid artist snapshot: %s", row.ref)
    await s.commit()
    pages = [*sorted(live.values(), key=priority, reverse=True), *sorted(saved, key=priority, reverse=True)]
    records = list(dict.fromkeys([*(p.artist.ref for p in pages), *(r.ref for r in rows)]))
    if not pages:
        return CatalogArtist(ref=f"artist:{who.id}", source="nd", id=str(who.id), name=who.name,
                             hub_artist_id=who.id), records, [], []
    main = pages[0]
    spotify_pages = [p for p in pages if p.artist.source == "sp"]
    fans = [p.artist.nb_fans for p in pages if p.artist.nb_fans and p.artist.source == main.artist.source]
    artist = main.artist.model_copy(update={"name": who.name, "hub_artist_id": who.id,
                                             "nb_fans": sum(fans) if fans else main.artist.nb_fans})
    if spotify_pages:
        photo = spotify_pages[0].artist
        artist.picture_url = artist.picture_url or photo.picture_url
        artist.picture_small_url = artist.picture_small_url or photo.picture_small_url
        artist.banner_url = photo.banner_url
    sources = [await _source(p) for p in pages] if include_sources else []
    return artist, records, sources, pages


async def _artist_albums(
    s: AsyncSession, albums: list[CatalogAlbum], progress: SourceProgress | None = None, *, discover: bool = True,
) -> dict[str, list[CatalogAlbum]]:
    by_ref: dict[str, CatalogAlbum] = {}
    for a in albums:
        by_ref.setdefault(a.ref, a)
    rows = list(by_ref.values())
    confirmed = (await release_matches.discover(s, rows, lambda a: _tracked(progress, a.source, get_album(a.ref)))
                 if discover else await release_matches.groups_for(s, by_ref))
    groups: dict[str, list[CatalogAlbum]] = {}
    singles = []
    for a in rows:
        if group := confirmed.get(a.ref):
            head = release_matches.combined(group)
            groups.setdefault(head.ref, [head, *(other for other in group if other.ref != head.ref)])
        else:
            singles.append(a)
    for a in singles:
        matches = [group for group in groups.values()
                   if all(same_release(a, b, linked_profiles=True) for b in group)
                   and all(sum(same_release(peer, b, linked_profiles=True)
                               for peer in singles if peer.source == a.source) == 1
                           for b in group)]
        if len(matches) == 1:
            matches[0].append(a)
        else:
            groups[a.ref] = [a]
    return groups


def _album_sources(group: list[CatalogAlbum]) -> list[str]:
    return list(dict.fromkeys(CATALOG_SERVICES[a.source] for a in group if a.source in CATALOG_SERVICES))


async def _library_artist_albums(s: AsyncSession, artist_id: int, *, with_tracks: bool = False) -> list[CatalogAlbum]:
    ids = list(await s.scalars(select(AlbumArtist.album_id).where(AlbumArtist.artist_id == artist_id)))
    return [album for aid in ids if (album := await registry.library_album(s, aid, with_tracks=with_tracks)) is not None]


ARTIST_URLS = {"dz": "https://www.deezer.com/artist/{}", "ym": "https://music.yandex.ru/artist/{}",
               "sp": "https://open.spotify.com/artist/{}"}


def artist_profile_url(ref: str) -> str | None:
    source, _, ident = ref.partition(":")
    template = ARTIST_URLS.get(source)
    return template.format(quote(ident, safe="")) if template and ident else None


async def _source(p: ArtistPage) -> ArtistSourceOut:
    """A record of a catalog as that catalog shows the artist: their name and picture there, how many follow them —
    and, where the catalog says it (Yandex), how many listened in the last month."""
    a = p.artist
    heard = None
    if a.source == "ym" and svc.yandex is not None:
        try:
            heard = await svc.yandex.listeners(a.id)
        except Exception as e:
            log.info("artist %s: listeners not read: %r", a.ref, e)
    return ArtistSourceOut(service=CATALOG_SERVICES[a.source] if a.source in ARTIST_URLS else "catalog", ref=a.ref, name=a.name,
                           picture_url=a.picture_small_url or a.picture_url, followers=a.nb_fans, listeners=heard,
                           monthly_listeners=a.monthly_listeners,
                           releases=len(p.albums), url=artist_profile_url(a.ref))


ALBUM_URLS = {"dz": "https://www.deezer.com/album/{}", "ym": "https://music.yandex.ru/album/{}",
              "sp": "https://open.spotify.com/album/{}"}
TWIN_WAIT_S = 4.0  # a release's page does not wait longer for the other catalog


def same_release(a: CatalogAlbum, b: CatalogAlbum, *, linked_profiles: bool = False) -> bool:
    """Recognize the same catalog title when neither provider gives conflicting edition metadata."""
    from app.library import artists

    def year(x: CatalogAlbum) -> int | None:
        return x.release_date.year if x.release_date else x.year

    if a.ref == b.ref or (a.source == b.source and (not a.artist_ref or a.artist_ref == b.artist_ref)):
        return False
    if not release_matches.compatible(a, b, linked_profiles=linked_profiles):
        return False
    def title(x: CatalogAlbum) -> str:
        base, suffix = split_suffix(x.title)
        return artists.fold(base if suffix.lstrip(" ([–-").casefold().startswith(("prod. ", "prod by ")) else x.title)

    if title(a) != title(b):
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

        async def match(ask: Awaitable[SearchResults]) -> CatalogAlbum | None:
            result = await asyncio.wait_for(ask, TWIN_WAIT_S)
            return next((b for b in result.albums if same_release(a, b)), None)

        results = await asyncio.gather(*(_tracked(progress, src, match(ask)) for src, ask in asks.items()),
                                       return_exceptions=True)
        return [result for result in results if isinstance(result, CatalogAlbum)]

    for other in await twins():
        links.append(ServiceLinkOut(service=CATALOG_SERVICES[other.source], url=ALBUM_URLS[other.source].format(other.id)))
    return links


async def get_album(ref: str, *, credited: bool = False) -> CatalogAlbum:
    """`credited`: with everyone credited on each track (an album's own page; costs a request a track, once)."""
    src, id_ = _split(ref)
    try:
        return await svc.album(f"{src}:{id_}", credited=credited)
    except Exception as e:
        raise http_error(e, src, "Альбом не найден") from e


@router.get("/track/{ref}/cover", response_class=Response)
async def catalog_track_cover(ref: str, user: User = Depends(current_user)) -> RedirectResponse:
    """Resolve artwork only when a browser needs it. Cached image URLs remain useful after the metadata expires."""
    src, ident = _split(ref)
    if src not in COVER_CATALOGS:
        raise HTTPException(404, "Нет обложки")

    def image(card: dict) -> str | None:
        return next((v for k in ("cover_small_url", "cover_url")
                     if isinstance(v := card.get(k), str) and covers.allowed(v)), None)

    async def cached_album_image(album_ref: str | None) -> str | None:
        if not album_ref:
            return None
        album_src, album_id = split_ref(album_ref)
        return image(await cache_get(f"{album_src}:album:{album_id}", allow_expired=True) or {})

    key = f"track-cover:{ref}"
    url = await cache_get(key)
    if not isinstance(url, str) or not covers.allowed(url):
        card = await cache_get(f"{src}:track:{ident}", allow_expired=True) or {}
        try:
            url = image(card) or await cached_album_image(card.get("album_ref"))
            if url is None:
                track = await svc.track(ref)
                url = image(track.model_dump())
                if url is None and track.album_ref:
                    url = await cached_album_image(track.album_ref) or image((await svc.album(track.album_ref)).model_dump())
        except Exception as exc:
            raise http_error(exc, src, "Обложка не найдена") from exc
        if url is None:
            raise HTTPException(404, "Нет обложки", headers={"Cache-Control": "no-store"})
        await cache_set(key, url, TRACK_COVER_TTL_S)
    return RedirectResponse(f"/api/covers?{urlencode({'url': url})}", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/artist/{ref}", response_model=ArtistPageOut)
async def artist(ref: str, request: Request, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")):
    if "application/x-ndjson" not in request.headers.get("accept", ""):
        return await _artist_response(s, ref, user.id)

    async def run(emit: EmitProgress) -> ArtistPageOut:
        async with session_scope() as session:
            return await _artist_response(session, ref, user.id, SourceProgress(emit))

    return progress_stream(run, "Не удалось загрузить исполнителя")


async def _artist_response(s: AsyncSession, ref: str, user_id: int,
                           progress: SourceProgress | None = None) -> ArtistPageOut:
    """The page kept (`app.artist_pages`) at once — brought up to date behind it when it is old; the first one is
    put together here, of the records known, and completed by the warming."""
    from app import artist_pages
    from app.library import artists

    ident = registry.numeric_id(ref)
    who = await artists.by_id(s, ident) if ident is not None else await artists.by_ref(s, ref)
    if who is not None and (kept := await artist_pages.read(who.id)) is not None:
        try:
            page = ArtistAssembly.model_validate(kept.data)
        except ValidationError:
            page = None
        if page is not None and await _still_theirs(s, who, page):
            if kept.stale:
                artist_pages.ask([who.id])
            return await present_artist(s, who, page, user_id)
    warming = artist_pages.warming()
    page = await assemble_artist(s, ref, progress=progress, tie=not warming)
    await artist_pages.write(page.who_id, page.model_dump(mode="json"), complete=not warming)
    if warming:
        artist_pages.ask([page.who_id])
    who = await artists.by_id(s, page.who_id)
    return await present_artist(s, who, page, user_id)


class RankedTrack(BaseModel):
    track: CatalogTrack
    source: str


class ArtistAssembly(BaseModel):
    """An artist's page as the catalogs give it, the same for everyone: what is kept (`app.artist_pages`). What is
    of a listener (♥, the library's copies) and what the Hub's own choices are (the photo, the wide picture, the
    library's own releases) is put on it when it is shown (`present_artist`)."""

    who_id: int
    # who the artist is called here and the records tied to them, when it was put together: a page of another name
    # or of other records is not theirs any more (`_still_theirs`), nor one of other releases left out as a namesake's
    name: str
    profile_refs: list[str]
    excluded: int
    artist: CatalogArtist
    records: list[str]
    sources: list[ArtistSourceOut]
    albums: list[CatalogAlbum]  # one of each release, without its tracks
    found_in: dict[str, list[str]]  # of a release: the catalogs that have it
    ranked: list[RankedTrack]
    has_pages: bool
    banner: str | None  # the wide picture found (the Hub's own choice is put over it when shown)


def _excluded(records: list[str]) -> int:
    return sum(len(namesakes.of(r)) for r in records)


async def _still_theirs(s: AsyncSession, who: Any, page: ArtistAssembly) -> bool:
    from app.library import artists

    return (page.name == who.name and page.profile_refs == sorted(await artists.profiles(s, who.id))
            and page.excluded == _excluded(page.records))


async def assemble_artist(s: AsyncSession, ref: str, *, progress: SourceProgress | None = None,
                          tie: bool = True, timer: _SourceTimer | None = None) -> ArtistAssembly:
    """What the catalogs say of the artist, put together: their records, releases (one of each), the most listened
    tracks, the wide picture. How long each step and each catalog took goes to the log."""
    from app.library import artists, looks

    t0 = time.monotonic()
    steps: list[str] = []

    def step(name: str, since: float) -> float:
        now = time.monotonic()
        steps.append(f"{name} {now - since:.1f} s")
        return now

    timer = timer or _SourceTimer(progress)
    observed: set[str] = set()
    profile, records, sources, pages = await whole_artist(s, ref, progress=timer, tie=tie, observed=observed)
    # what each record has of its own, as its page says — for nothing: an empty one is untied (`catalog.profiles`)
    for page in pages:
        if page.artist.source in ("sp", "dz", "ym"):
            await profiles.record(s, page.artist.ref, profiles.own(page.artist.ref, page.albums))
    await s.commit()  # who the record is of is known from now on
    t = step("records", t0)
    groups = await _artist_albums(s, [a for page in pages for a in page.albums], timer)
    fresh_pages = [page for page in pages if page.artist.ref in observed and page.albums]
    if fresh_pages:
        await discographies.save(s, (a for page in fresh_pages for a in page.albums), {
            page.artist.ref: {a.ref for a in page.albums} for page in fresh_pages
        }, set(), summary=True)
        await s.commit()
        notify()
    t = step("releases", t)
    who = await artists.by_id(s, profile.hub_artist_id)
    heads = [group[0].model_copy(update={"tracks": None}) for group in groups.values()]
    said, _ = looks.banner(who.id, await looks.of(s, who.id))

    async def found_banner() -> str | None:
        if said:
            return None
        return profile.banner_url or (await banners.url_of(
            profile, [t.title for p in pages for t in p.top_tracks] + [a.title for a in heads]) if pages else None)

    ranked, banner = popular.ranked(pages), await found_banner()
    step("picture", t)
    log.info("artist %s (%s)%s: %.1f s — %s; %s", who.id, who.name, "" if tie else " without the search of records",
             time.monotonic() - t0, ", ".join(steps), timer.said())
    return ArtistAssembly(
        who_id=who.id, name=who.name, profile_refs=sorted(await artists.profiles(s, who.id)),
        excluded=_excluded(records), artist=profile, records=records, sources=sources, albums=heads,
        found_in={key: _album_sources(group) for key, group in groups.items()},
        ranked=[RankedTrack(track=t, source=src) for t, src in ranked], has_pages=bool(pages), banner=banner)


class _SourceTimer(SourceProgress):
    """The progress the page reports (if it does), and how long each catalog took, for the log; `errors`: the
    catalogs that failed (the warming waits longer then)."""

    def __init__(self, inner: SourceProgress | None = None):
        super().__init__(inner.emit if inner is not None else (lambda kind, data: None))
        self.inner = inner
        self.took: dict[str, float] = {}
        self.errors: set[str] = set()

    async def follow[T](self, service: str, work: Awaitable[T], outcome: Callable[[T], SourceState]) -> T:
        t0 = time.monotonic()
        try:
            if self.inner is not None:
                return await self.inner.follow(service, work, outcome)
            return await super().follow(service, work, outcome)
        except HTTPException as e:
            if e.status_code != 404:
                self.errors.add(service)
            raise
        except Exception:
            self.errors.add(service)
            raise
        finally:
            self.took[service] = max(self.took.get(service, 0.0), time.monotonic() - t0)

    def said(self) -> str:
        took = ", ".join(f"{k} {v:.1f} s" for k, v in sorted(self.took.items(), key=lambda kv: -kv[1]))
        return f"slowest: {took or 'nothing asked'}" + (f"; failed: {', '.join(sorted(self.errors))}" if self.errors else "")


async def present_artist(s: AsyncSession, who: Any, page: ArtistAssembly, user_id: int) -> ArtistPageOut:
    """`page` as this listener sees it: ♥ and the library's copies, the library's own releases, the photo and the
    wide picture the listeners chose. Only the database is asked."""
    from app.library import looks, versions

    profile = page.artist
    _, _, saved = await discographies.stored(s, who, with_tracks=False)
    groups = await _artist_albums(s, [*saved, *page.albums], discover=False) if saved else {}
    albums = await annotate_albums(s, [group[0] for group in groups.values()] if groups else page.albums, user_id)
    for album in albums:
        album.found_in = list(dict.fromkeys([*page.found_in.get(album.ref, []), *_album_sources(groups.get(album.ref, []))]))
    represented = {a.library_album_id for a in albums}
    local = [a for a in await _library_artist_albums(s, who.id) if int(a.id) not in represented]
    albums.extend(await annotate_albums(s, local, user_id))
    albums = await collapse_editions(s, albums, user_id)
    albums.sort(key=lambda a: (a.release_date.year if a.release_date else a.year or 0,
                               a.release_date.month if a.release_date else 0,
                               a.release_date.day if a.release_date else 0), reverse=True)
    look = await looks.of(s, who.id)
    chosen = await looks.photo(s, who, look, chosen_only=True)
    if chosen:
        profile = profile.model_copy(update={"picture_url": chosen[0], "picture_small_url": chosen[1]})
    said, own_banner = looks.banner(who.id, look)
    banner = own_banner if said else page.banner
    ranked = [(r.track, r.source) for r in page.ranked]
    if not page.has_pages:
        local_tracks = list(await s.scalars(select(Track).join(TrackArtist).where(
            TrackArtist.artist_id == who.id, Track.path.is_not(None),
        ).order_by(Track.id.desc()).limit(popular.WANT)))
        ranked = [(registry.library_track(t), "library") for t in local_tracks]
    # a song is among the most listened once: of its versions the preferred one
    tracks = await annotate_tracks(s, [t for t, _ in ranked], user_id)
    top = await versions.once(s, [(t, source) for t, (_, source) in zip(tracks, ranked, strict=True)],
                              lambda row: row[0].library_track_id, replace=lambda first, preferred: (preferred[0], first[1]))
    album_art = {a.ref: a for a in albums if a.cover_url or a.cover_small_url}
    for track, _ in top:
        if track.cover_url or track.cover_small_url:
            continue
        if album := album_art.get(track.album_ref):
            track.cover_url, track.cover_small_url = album.cover_url, album.cover_small_url
        elif track.source in COVER_CATALOGS:
            track.cover_url = track.cover_small_url = f"/api/catalog/track/{quote(track.ref, safe='')}/cover"
    return ArtistPageOut(
        artist=profile,
        top_tracks=[t for t, _ in top], top_track_sources=[source for _, source in top],
        banner_url=banner,
        albums=[a for a in albums if a.record_type == "album"],
        singles=[a for a in albums if a.record_type in ("single", "ep")],
        compilations=[a for a in albums if a.record_type == "compile"],
        excluded=page.excluded, profiles=page.records,
        sources=page.sources,  # where the artist is known: the catalog's records of them
    )


class WarmIn(Schema):
    refs: list[str] = Field(max_length=20)


@router.post("/artists/warm", status_code=204)
async def warm_artists(body: WarmIn, user: User = Depends(current_user)) -> Response:
    """These artists' pages are likely to be opened soon (of what plays now and next): put together beforehand."""
    from app import artist_pages

    artist_pages.ask([r for r in body.refs if 0 < len(r) <= 64])
    return Response(status_code=204)


@router.get("/artist/{ref}/banner", response_class=Response)
async def artist_banner(ref: str, user: User = Depends(current_user)):
    """The wide picture over the artist's page, as the Hub keeps it."""
    data = await banners.image_of(ref)
    if data is None:
        raise HTTPException(404, "Нет картинки")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=31536000, immutable"})


class PictureOut(Schema):
    """A picture of an artist or an album, and the name it is of: where only a ref is known (a player's line)."""

    url: str | None
    name: str | None


@router.get("/artist/{ref}/photo")
async def artist_photo(ref: str, user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")) -> PictureOut:
    from app.library import artists, looks

    ident = registry.numeric_id(ref)
    who = await artists.by_id(s, ident) if ident is not None else await artists.by_ref(s, ref)
    name = who.name if who else None
    if who is not None and (pic := await looks.photo(s, who)):
        return PictureOut(url=pic[1], name=name)
    if ident is not None:
        records = await artists.profiles(s, who.id) if who else []
        for record in records:
            if (a := await looks.profile_card(record)) and (url := a.picture_small_url or a.picture_url):
                return PictureOut(url=url, name=name)
        return PictureOut(url=None, name=name)
    a = await looks.profile_card(ref)
    return PictureOut(url=(a.picture_small_url or a.picture_url) if a else None, name=name or (a.name if a else None))


@router.get("/namesakes", response_model=list[NamesakeOut])
async def namesakes_list(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """The releases said to be a namesake's, by artist: where they are brought back («Скрытое»)."""
    return await namesakes.listed(s)


class NamesakesExcludedOut(Schema):
    excluded: int  # releases taken off the artist now
    total: int  # all the artist's releases said to be a namesake's


class NamesakesRestoredOut(Schema):
    restored: int
    total: int


@router.post("/namesakes")
async def namesakes_exclude(body: NamesakeIn, user: User = Depends(current_user),
                            s: AsyncSession = Depends(get_session, scope="function")) -> NamesakesExcludedOut:
    """«Это другой TAK»: these releases the catalog files under the artist are not theirs — for everyone here."""
    src, id_ = _split(body.artist_ref)
    if src != "dz" or svc.deezer is None or not body.album_refs:
        raise HTTPException(400, "Нужен исполнитель каталога и его релизы")
    want = set(body.album_refs)
    try:
        artist = await svc.deezer.get_artist(id_)
        albums = [a for a in await svc.deezer.get_artist_albums(id_, everyones=True) if a.ref in want]
    except Exception as e:
        raise http_error(e, "deezer", "Исполнитель не найден") from e
    n = await namesakes.exclude(s, user.id, body.artist_ref, artist.name, albums)
    await s.commit()
    return NamesakesExcludedOut(excluded=n, total=len(namesakes.of(body.artist_ref)))


@router.post("/namesakes/restore")
async def namesakes_restore(body: NamesakeIn, user: User = Depends(current_user),
                            s: AsyncSession = Depends(get_session, scope="function")) -> NamesakesRestoredOut:
    """They are the artist's after all."""
    n = await namesakes.restore(s, body.artist_ref, body.album_refs)
    await s.commit()
    return NamesakesRestoredOut(restored=n, total=len(namesakes.of(body.artist_ref)))


class HiddenArtistIn(Schema):
    ref: str = Field(min_length=3, max_length=64, pattern=r"^[a-z]+:.+$")
    name: str = Field(min_length=1, max_length=512)
    picture_url: str | None = Field(None, max_length=1024)


class HiddenArtistOut(Schema):
    ref: str
    name: str
    picture_url: str | None = None
    hidden_at: datetime


@router.get("/hidden-artists", response_model=list[HiddenArtistOut])
async def hidden_artists(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """The artist profiles hidden from the search by hand («Скрытое»)."""
    return await profiles.listed(s)


@router.post("/hidden-artists", status_code=204)
async def hide_artist(body: HiddenArtistIn, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")) -> None:
    """«Скрыть из поиска»: for the whole server; «Показать скрытые» still shows it."""
    await profiles.hide(s, user.id, body.ref, body.name, body.picture_url)
    await s.commit()


@router.delete("/hidden-artists/{ref}", status_code=204)
async def show_artist(ref: str, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")) -> None:
    await profiles.show(s, ref)
    await s.commit()


class ArtistNamedOut(Schema):
    ref: str | None  # the artist's page; none: the catalog has nobody called so


@router.get("/artist-named")
async def artist_named(name: str, user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")) -> ArtistNamedOut:
    """The catalog's artist of this very name — where only a name is known (a track playing from a list that does
    not say who its artists are). `ref` null: the catalog has nobody called so."""
    from app.api.medialib import _in_catalog
    from app.library import artists

    local = await artists.holder(s, name)
    return ArtistNamedOut(ref=str(local.id) if local else await _in_catalog(name))


DISCOGRAPHY_PARALLEL = 4  # releases asked of the catalog at once (each is kept by the catalog's own cache after)


@router.get("/artist/{ref}/discography", response_model=DiscographyOut)
async def discography(ref: str, request: Request, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    """Every release of the artist with its tracks. NDJSON clients also receive live catalog statuses."""
    if "application/x-ndjson" not in request.headers.get("accept", ""):
        return await _discography(s, ref, user.id)

    async def run(emit: EmitProgress) -> DiscographyOut:
        async with session_scope() as session:
            return await _discography(session, ref, user.id, SourceProgress(emit))

    return progress_stream(run, "Не удалось получить дискографию")


def _spotify_discography_state(result: tuple[list[CatalogAlbum], bool, bool]) -> SourceState:
    albums, partial, pending = result
    if pending:
        return "searching"
    return "error" if partial else _availability(albums)


async def _discography(s: AsyncSession, ref: str, user_id: int, progress: SourceProgress | None = None) -> DiscographyOut:
    artist = await discographies.artist_for(s, ref)
    if artist:
        profile, records, albums = await discographies.stored(s, artist)
        if albums:
            refreshing = await discographies.request(s, artist.id)
            await s.commit()
            if refreshing:
                notify()
            return await _show_discography(s, profile, records, albums, user_id, refreshing=refreshing)
    profile, records, albums, partial, pending = await _refresh_discography(s, ref, progress=progress)
    refreshing = bool(records and await discographies.request(s, profile.hub_artist_id))
    await s.commit()
    if refreshing:
        notify()
    return await _show_discography(s, profile, records, albums, user_id, partial=partial, pending=pending,
                                   refreshing=refreshing)


async def _refresh_discography(
    s: AsyncSession, ref: str, progress: SourceProgress | None = None, *, wait: bool = False,
) -> tuple[CatalogArtist, list[str], list[CatalogAlbum], bool, bool]:
    observed: set[str] = set()
    profile, records, _, pages = await whole_artist(s, ref, include_sources=False, progress=progress, observed=observed)
    by_profile = {page.artist.ref: {a.ref for a in page.albums} for page in pages if page.artist.ref in observed}
    by_ref = {a.ref: a for page in pages for a in page.albums}
    complete: set[str] = set()
    partial = pending = False
    if svc.spotify is not None:
        for spotify_ref in (r for r in records if r.startswith("sp:")):
            try:
                releases, incomplete, in_progress = await _tracked(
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
                album = await get_album(a.ref)
                if a.nb_tracks and (not album.nb_tracks or album.nb_tracks < a.nb_tracks):
                    return album.model_copy(update={"nb_tracks": a.nb_tracks})
                return album

        try:
            return await _tracked(progress, a.source, fetch())
        except Exception as e:
            log.info("discography of %s: no tracks of %s: %r", ref, a.ref, e)
            return a

    artist = await s.get_one(Artist, profile.hub_artist_id)
    _, _, stored = await discographies.stored(s, artist)
    seen_now = set().union(*by_profile.values())
    for record in stored:
        if ((not wait or record.ref not in seen_now) and (fresh := by_ref.get(record.ref))
                and fresh.tracks is None and record.tracks is not None
                and (fresh.nb_tracks is None or fresh.nb_tracks == len(record.tracks))):
            by_ref[record.ref] = fresh.model_copy(update={"tracks": record.tracks})
    detailed = list(await asyncio.gather(*(whole(a) for a in by_ref.values())))
    await discographies.save(s, detailed, by_profile, complete)
    if wait:
        failed = (partial or any(lookup.source_available(r) and r not in observed and r not in complete for r in records)
                  or any(a.tracks is None for a in detailed))
        artist.discography_refresh_after = utcnow() + (discographies.RETRY if failed else discographies.REFRESH)
    await s.commit()
    notify()
    profile, records, albums = await discographies.stored(s, artist)
    return profile, records, albums, partial, pending


async def _show_discography(
    s: AsyncSession, profile: CatalogArtist, records: list[str], releases: list[CatalogAlbum],
    user_id: int, *, partial: bool = False, pending: bool = False, refreshing: bool = False,
) -> DiscographyOut:
    groups = await _artist_albums(s, releases, discover=False)
    observed_at, unlisted = await discographies.observations(s, profile.hub_artist_id)
    albums = [group[0] for group in groups.values()]
    # ownership of every track in one go, then back to its release
    flat = [t for a in albums for t in (a.tracks or [])]
    told = iter(await annotate_tracks(s, flat, user_id))
    outs = await annotate_albums(s, [a.model_copy(update={"tracks": None}) for a in albums], user_id)
    for o, a, group in zip(outs, albums, groups.values(), strict=True):
        o.found_in = _album_sources(group)
        o.catalog_unlisted = all(record.ref in unlisted for record in group)
        if a.tracks is not None:
            o.tracks = [next(told) for _ in a.tracks]
            owned = sum(1 for t in o.tracks if t.owned)
            o.owned_count = owned
            o.owned_status = "full" if owned and owned >= len(o.tracks) else ("partial" if owned else "none")
    represented = {a.library_album_id for a in outs}
    local = [a for a in await _library_artist_albums(s, profile.hub_artist_id, with_tracks=True)
             if int(a.id) not in represented]
    outs.extend(await annotate_albums(s, local, user_id))
    outs = await collapse_editions(s, outs, user_id)
    outs.sort(key=lambda a: (a.release_date.year if a.release_date else a.year or 0,
                             a.release_date.month if a.release_date else 0,
                             a.release_date.day if a.release_date else 0), reverse=True)
    return DiscographyOut(artist=profile, albums=outs, excluded=sum(len(namesakes.of(r)) for r in records),
                          profiles=records, spotify_partial=partial, spotify_pending=pending, refreshing=refreshing,
                          observed_at=observed_at)


async def _release_record(
    s: AsyncSession, ref: str, *, credited: bool = True, progress: SourceProgress | None = None,
) -> tuple[CatalogAlbum, list[CatalogAlbum], CatalogRelease | None, list[str]]:
    ident = registry.numeric_id(ref)
    local_id = registry.numeric_id(ref[4:]) if ref.startswith("lib:") else None
    if local_id is not None:
        _, local = await registry.addresses(s, (), [local_id])
        row = await registry.by_address(s, str(local[local_id]) if local_id in local else ref)
    else:
        row = await registry.by_address(s, ref)
    if ident is not None and row is None:
        raise HTTPException(404, "Альбом не найден")
    if row:
        row = await registry.primary(s, row)
        members = await registry.editions(s, row)
        if len(members) > 1:
            refs = await registry.edition_refs(s, [member.id for member in members])
            attached = await release_links.links(s, [member.id for member in members[1:]])
            return (await registry.combined_edition(s, members),
                    [registry.edition_snapshot(member) for member in members], row,
                    [ref for member in members if member.id not in attached for ref in refs.get(member.id, [])])
    saved = CatalogAlbum.model_validate(row.album_json) if row and row.album_json else None
    if row and (saved is None or saved.tracks is None):
        stored = list(await s.scalars(select(CatalogReleaseRef.album_json).where(
            CatalogReleaseRef.release_id == row.id, CatalogReleaseRef.album_json.is_not(None),
        ).order_by(CatalogReleaseRef.ref)))
        if stored:
            saved = CatalogAlbum.model_validate(max(stored, key=lambda a: len(a.get("tracks") or [])))
    external = await registry.refs(s, row.id) if row else ([ref] if local_id is None else [])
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
            live = await _tracked(progress, source_ref.partition(":")[0], ask)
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
        title, others = release_matches.readable(live.title, [
            known.title, *known.alternate_titles, *(a.title for a in group),
        ])

        def one(t: CatalogTrack, alternatives: dict[str, list[CatalogTrack]] = alternatives) -> CatalogTrack:
            name, names = release_matches.readable(t.title, [
                *t.alternate_titles, *(n for m in alternatives.get(t.ref, []) for n in [m.title, *m.alternate_titles]),
            ])
            return release_matches.combined_track([t, *(m for m in alternatives.get(t.ref, []) if m.ref != t.ref)]) \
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


@router.get("/album/{ref}", response_model=AlbumOut)
async def album(ref: str, request: Request, user: User = Depends(current_user),
                s: AsyncSession = Depends(get_session, scope="function")):
    if "application/x-ndjson" not in request.headers.get("accept", ""):
        return await _album_response(s, ref, user.id)

    async def run(emit: EmitProgress) -> AlbumOut:
        async with session_scope() as session:
            return await _album_response(session, ref, user.id, SourceProgress(emit))

    return progress_stream(run, "Не удалось загрузить альбом")


@router.get("/album/{ref}/artwork")
async def album_artwork(ref: str, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")) -> PictureOut:
    """A destination's name and artwork, without building the album page or crediting its tracks."""
    row = await registry.by_address(s, ref)
    if row:
        row = await registry.primary(s, row)
    local_id = row.album_id if row else None
    if local_id is None and ref.startswith("lib:"):
        local_id = registry.numeric_id(ref[4:])
    local = await s.get(Album, local_id) if local_id is not None else None
    saved = (row.album_json or {}) if row else {}
    name = local.title if local else saved.get("title")
    if local and (url := album_cover_url(local)):
        return PictureOut(url=f"{url}&size=96", name=name)
    fallback = f"/api/library/albums/{local.id}/cover?size=96" if local else None
    if url := saved.get("cover_small_url") or saved.get("cover_url"):
        return PictureOut(url=url, name=name)
    refs = await registry.refs(s, row.id) if row else [ref]
    await s.commit()
    external = [r for r in refs if ":" in r and r.partition(":")[0] in COVER_CATALOGS]
    for record in external:
        source, ident = _split(record)
        saved = await cache_get(f"{source}:album:{ident}", allow_expired=True) or {}
        name = name or saved.get("title")
        if url := saved.get("cover_small_url") or saved.get("cover_url"):
            return PictureOut(url=url, name=name)
    for record in external:
        try:
            album = await get_album(record)
        except HTTPException:
            continue
        name = name or album.title
        if url := album.cover_small_url or album.cover_url:
            return PictureOut(url=url, name=name)
    return PictureOut(url=fallback, name=name)


async def _album_response(s: AsyncSession, ref: str, user_id: int,
                          progress: SourceProgress | None = None) -> AlbumOut:
    a, group, registered, refs = await _release_record(s, ref, progress=progress)
    if registered:
        count = len(await registry.editions(s, registered))
        if count > 1:
            out = (await annotate_albums(s, [a], user_id))[0]
            return _edition_out(out, registered, refs, count)
    if group:
        links = [ServiceLinkOut(service=CATALOG_SERVICES[b.source], url=ALBUM_URLS[b.source].format(b.id))
                 for b in sorted(group, key=lambda b: b.ref != a.ref) if b.source in ALBUM_URLS]
    else:
        links = await album_links(a, progress) if a.source in ALBUM_URLS else []
    if not group and a.source != "sp" and a.tracks and svc.spotify is not None:
        spotify = next((link.url.rsplit("/", 1)[-1] for link in links if link.service == "spotify"), None)
        if spotify:
            try:
                linked = await _tracked(progress, "sp", asyncio.wait_for(svc.spotify.album(spotify), TWIN_WAIT_S))
                a.tracks = [t.model_copy(update={"spotify_id": m.id, "spotify_plays": m.spotify_plays})
                            if (m := matched_track(t, linked.tracks or [])) else t for t in a.tracks]
            except Exception as error:
                log.info("Spotify album plays %s unavailable: %r", spotify, error)
    out = (await annotate_albums(s, [a], user_id))[0]
    local_id = registered.album_id if registered and registered.album_id is not None else out.library_album_id
    row = await registry.opened(s, a, refs, local_id)
    out.release_id = row.id
    out.found_in = _album_sources(group)
    out.links = links
    return out


def _edition_links(refs: list[str]) -> list[ServiceLinkOut]:
    return [ServiceLinkOut(service=CATALOG_SERVICES[source], url=ALBUM_URLS[source].format(ident))
            for ref in dict.fromkeys(refs) if (source := ref.partition(":")[0]) in ALBUM_URLS
            and (ident := ref.partition(":")[2])]


def _edition_out(out: AlbumOut, root: CatalogRelease, refs: list[str], count: int) -> AlbumOut:
    out.release_id = root.id
    out.library_album_id = root.album_id
    out.edition_count = count
    out.links = _edition_links(refs)
    out.found_in = _edition_sources(refs)
    return out


def _edition_sources(refs: list[str]) -> list[str]:
    return list(dict.fromkeys(CATALOG_SERVICES[source] for ref in refs
                              if (source := ref.partition(":")[0]) in CATALOG_SERVICES))


async def collapse_editions(s: AsyncSession, albums: list[AlbumOut], user_id: int) -> list[AlbumOut]:
    ids = {album.release_id for album in albums if album.release_id is not None}
    if not ids:
        return albums
    children = list(await s.scalars(select(CatalogRelease).where(
        CatalogRelease.edition_of_id.in_(ids),
    ).order_by(CatalogRelease.id)))
    if not children:
        return albums
    members: dict[int, list[CatalogRelease]] = {}
    for row in children:
        members.setdefault(row.edition_of_id, []).append(row)
    roots = list(await s.scalars(select(CatalogRelease).where(CatalogRelease.id.in_(members))))
    refs = await registry.edition_refs(s, [row.id for row in [*roots, *children]])
    attached = await release_links.links(s, [row.id for row in children])
    with_tracks = {album.release_id for album in albums if album.tracks is not None}
    combined = []
    for root in roots:
        group = [root, *members[root.id]]
        album = await registry.combined_edition(s, group)
        if root.id not in with_tracks:
            album.tracks = None
        combined.append(album)
    annotated = await annotate_albums(s, combined, user_id)
    cards = {
        root.id: _edition_out(out, root, [ref for row in (root, *members[root.id]) if row.id not in attached
                                         for ref in refs.get(row.id, [])],
                              1 + len(members[root.id]))
        for root, out in zip(roots, annotated, strict=True)
    }
    active = {album.release_id for album in albums if not album.catalog_unlisted}
    for ident, card in cards.items():
        card.catalog_unlisted = ident not in active
    out = []
    seen = set()
    for album in albums:
        if album.release_id in cards:
            if album.release_id not in seen:
                out.append(cards[album.release_id])
                seen.add(album.release_id)
        else:
            out.append(album)
    return out


async def _registered_edition(s: AsyncSession, ref: str, user_id: int) -> CatalogRelease:
    album, _, row, refs = await _release_record(s, ref)
    if row and len(await registry.editions(s, row)) > 1:
        return row
    library_id = row.album_id if row and row.album_id else (await annotate_albums(s, [album], user_id))[0].library_album_id
    return await registry.opened(s, album, refs, library_id)


@router.get("/album/{ref}/editions", response_model=list[AlbumEditionOut])
async def album_editions(ref: str, compare_with: int | None = None, user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    from app.api.schemas import AlbumEditionTrackOut
    from app.catalog import corrections

    row = await registry.by_address(s, ref)
    root = await registry.primary(s, row) if row else await _registered_edition(s, ref, user.id)
    members = await registry.editions(s, root)
    refs = await registry.edition_refs(s, [member.id for member in members])
    attached = await release_links.links(s, [member.id for member in members])
    original = await registry.by_address(s, str(compare_with)) if compare_with is not None else root
    base_tracks = registry.edition_snapshot(original).tracks if original and original.album_json else None
    compare_album = await registry.combined_edition(s, await registry.editions(s, original), include_attached=False) \
        if compare_with is not None and original and original.album_json else None
    snapshots = await corrections.albums(s, [registry.edition_snapshot(member) for member in members])
    from app.library.artists import reader_of

    people = await reader_of(s, [*snapshots, *([compare_album] if compare_album else [])])
    out = []
    for member, album in zip(members, snapshots, strict=True):
        tracks = album.tracks or []
        matching = {j for _, j in edition_pairs(base_tracks, tracks, people)} if base_tracks else set()
        linked = attached.get(member.id)
        proposed = {pair.track.ref: pair.label for pair in release_links.matches(compare_album, album, people)} if compare_album else {}
        out.append(AlbumEditionOut(
            release_id=member.id, title=album.title, artist=album.artist,
            year=album.year or (album.release_date.year if album.release_date else None),
            release_date=album.release_date, attached=linked is not None, record_type=album.record_type,
            cover_url=album.cover_url if album.source != "nd" or member.album_id else None,
            track_count=album.nb_tracks if album.nb_tracks is not None else len(album.tracks) if album.tracks else None,
            sources=_edition_sources(refs.get(member.id, [])),
            links=_edition_links(refs.get(member.id, [])),
            tracks=[AlbumEditionTrackOut(title=t.title, duration_s=t.duration_s, disc_no=t.disc_no, track_no=t.track_no,
                                         additional=(t.ref in linked and linked[t.ref].relation == "version")
                                         if linked is not None else (bool(proposed.get(t.ref)) if proposed else bool(base_tracks and j not in matching)))
                    for j, t in enumerate(tracks)],
        ))
    return out


class ReleaseIdOut(Schema):
    release_id: int  # the release it went into


@router.post("/album/{ref}/editions")
async def add_album_edition(ref: str, body: AlbumEditionIn, user: User = Depends(current_user),
                            s: AsyncSession = Depends(get_session, scope="function")) -> ReleaseIdOut:
    target = await _registered_edition(s, ref, user.id)
    source = await registry.by_address(s, body.source_ref)
    if source is None or source.edition_of_id is None:
        source = await _registered_edition(s, body.source_ref, user.id)
    target_id, undo = await merge_release_editions(s, user, target.id, source.id)
    if "library" in undo:
        await _after_edit(s, user, undo["album_id"])
    return ReleaseIdOut(release_id=target_id)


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
        for row, matches in zip(children, pairs, strict=True):
            try:
                await release_links.store(s, row.id, matches)
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
        for row in children:
            row.edition_of_id = target.id
        await s.flush()
        return target.id, {"source": source.id, "target": target.id, "children": [row.id for row in children[1:]],
                           "source_album_id": source.album_id, "attached": True}
    if require_confirmed_attachment:
        raise HTTPException(422, "Автоматическая привязка требует сингл или EP и основной альбом")
    target_album = await access.need_own_album(s, user, target.album_id) if target.album_id is not None else None
    source_album = await access.need_own_album(s, user, source.album_id) if source.album_id is not None else None
    if source_album and target_album is None:
        target_album = await get_or_create_album(s, release_spec(registry.edition_snapshot(target), user))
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
        from app.models import CatalogReleaseTrackLink

        await s.execute(delete(CatalogReleaseTrackLink).where(
            CatalogReleaseTrackLink.release_id.in_([source.id, *undo["children"]]),
        ))
    source.edition_of_id, source.album_id = None, undo["source_album_id"]
    await s.execute(update(CatalogRelease).where(
        CatalogRelease.id.in_(undo["children"]), CatalogRelease.edition_of_id == target.id,
    ).values(edition_of_id=source.id))
    return False


async def editable_release(s: AsyncSession, ref: str) -> tuple[CatalogAlbum, Album | None]:
    release, group, registered, _ = await _release_record(s, ref, credited=False)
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


@router.put("/album/{ref}/cover", response_model=LibAlbumOut)
async def put_catalog_cover(ref: str, file: UploadFile = File(...), source: str = Form("upload"),
                            user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """Keep the listener's cover in the library's record of this release, even before its files arrive."""
    data = await read_cover_upload(file)
    release, local = await editable_release(s, ref)
    if local is None:
        try:
            await asyncio.to_thread(tagger.prepare_cover, data)
        except ValueError as e:
            raise HTTPException(400, "Не удалось прочитать картинку") from e
        await lock_library(s)
        local = await get_or_create_album(s, release_spec(release, user))
        await s.commit()
    return await save_album_cover(s, user, local, data, {"source": "search" if source == "search" else "upload"})
