"""Spotify-like artist and album pages with library ownership (FR-4)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from pydantic import Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app import artist_pages, covers
from app.api.library import _after_edit
from app.api.library_covers import read_cover_upload, save_album_cover
from app.api.medialib import _in_catalog
from app.api.progress import progress_stream
from app.api.schemas.catalog import NamesakeIn, NamesakeOut
from app.api.schemas.library import AlbumEditionIn, AlbumEditionOut, AlbumEditionTrackOut, LibAlbumOut
from app.auth import current_user, require_perm
from app.catalog import (
    artist_page,
    artist_tracks,
    banners,
    corrections,
    discography_pages,
    namesakes,
    profiles,
    registry,
    release_editions,
    release_links,
    release_records,
)
from app.catalog.asking import EmitProgress, SourceProgress, ref_parts, tracked
from app.catalog.cache import cache_get, cache_set
from app.catalog.identity import edition_pairs, matched_track
from app.catalog.models import (
    CATALOG_SERVICES,
    CatalogNotFound,
    numeric_id,
    split_ref,
)
from app.catalog.schemas import AlbumOut, ArtistPageOut, ArtistTracksOut, DiscographyOut, ServiceLinkOut
from app.db import get_session, session_scope
from app.errors import EXTERNAL_ERRORS, http_error
from app.library import artists, looks, tagger
from app.library.artists import reader_of
from app.library.artwork import album_cover_url
from app.library.importer import get_or_create_album
from app.library.layout import lock_library
from app.library.owned import annotate_albums
from app.models.accounts import User
from app.models.library import Album
from app.schema import Schema
from app.services import svc

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/catalog", tags=["catalog"])
TRACK_COVER_TTL_S = 30 * 86400


@router.get("/track/{ref}/cover", response_class=Response)
async def catalog_track_cover(ref: str, user: User = Depends(current_user)) -> RedirectResponse:
    """Resolve artwork only when a browser needs it. Cached image URLs remain useful after the metadata expires."""
    src, ident = ref_parts(ref)
    if src not in artist_page.COVER_CATALOGS:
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
        except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as exc:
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

    ident = numeric_id(ref)
    who = await artists.by_id(s, ident) if ident is not None else await artists.by_ref(s, ref)
    if who is not None and (kept := await artist_pages.read(who.id)) is not None:
        try:
            page = artist_page.ArtistAssembly.model_validate(kept.data)
        except ValidationError:
            page = None
        if page is not None and await artist_page.still_theirs(s, who, page):
            if kept.stale:
                artist_pages.ask([who.id])
            return await artist_page.present_artist(s, who, page, user_id)
    warming = artist_pages.warming()
    page = await artist_page.assemble_artist(s, ref, progress=progress, tie=not warming)
    await artist_pages.write(page.who_id, page.model_dump(mode="json"), complete=not warming)
    if warming:
        artist_pages.ask([page.who_id])
    who = await artists.by_id(s, page.who_id)
    return await artist_page.present_artist(s, who, page, user_id)


class WarmIn(Schema):
    refs: list[str] = Field(max_length=20)


@router.post("/artists/warm", status_code=204)
async def warm_artists(body: WarmIn, user: User = Depends(current_user)) -> Response:
    """These artists' pages are likely to be opened soon (of what plays now and next): put together beforehand."""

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
    ident = numeric_id(ref)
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
async def namesakes_exclude(body: NamesakeIn, user: User = Depends(require_perm("edit_metadata")),
                            s: AsyncSession = Depends(get_session, scope="function")) -> NamesakesExcludedOut:
    """«Это другой TAK»: these releases the catalog files under the artist are not theirs — for everyone here."""
    src, id_ = ref_parts(body.artist_ref)
    if src != "dz" or svc.deezer is None or not body.album_refs:
        raise HTTPException(400, "Нужен исполнитель каталога и его релизы")
    want = set(body.album_refs)
    try:
        artist = await svc.deezer.get_artist(id_)
        albums = [a for a in await svc.deezer.get_artist_albums(id_, everyones=True) if a.ref in want]
    except (CatalogNotFound, *EXTERNAL_ERRORS) as e:
        raise http_error(e, "deezer", "Исполнитель не найден") from e
    n = await namesakes.exclude(s, user.id, body.artist_ref, artist.name, albums)
    await s.commit()
    return NamesakesExcludedOut(excluded=n, total=len(namesakes.of(body.artist_ref)))


@router.post("/namesakes/restore")
async def namesakes_restore(body: NamesakeIn, user: User = Depends(require_perm("edit_metadata")),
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
async def hide_artist(body: HiddenArtistIn, user: User = Depends(require_perm("edit_metadata")),
                      s: AsyncSession = Depends(get_session, scope="function")) -> None:
    """«Скрыть из поиска»: for the whole server; «Показать скрытые» still shows it."""
    await profiles.hide(s, user.id, body.ref, body.name, body.picture_url)
    await s.commit()


@router.delete("/hidden-artists/{ref}", status_code=204)
async def show_artist(ref: str, user: User = Depends(require_perm("edit_metadata")),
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

    local = await artists.holder(s, name)
    return ArtistNamedOut(ref=str(local.id) if local else await _in_catalog(name))


@router.get("/artist/{ref}/discography", response_model=DiscographyOut)
async def discography(ref: str, request: Request, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    """Every release of the artist with its tracks. NDJSON clients also receive live catalog statuses."""
    if "application/x-ndjson" not in request.headers.get("accept", ""):
        return await discography_pages.discography_page(s, ref, user.id)

    async def run(emit: EmitProgress) -> DiscographyOut:
        async with session_scope() as session:
            return await discography_pages.discography_page(session, ref, user.id, SourceProgress(emit))

    return progress_stream(run, "Не удалось получить дискографию")


@router.get("/artist/{ref}/tracks", response_model=ArtistTracksOut)
async def artist_all_tracks(ref: str, user: User = Depends(current_user),
                            s: AsyncSession = Depends(get_session, scope="function")) -> ArtistTracksOut:
    """Every playable deduplicated track across an artist's albums, singles, and EPs (no compilations)."""
    return await artist_tracks.artist_tracks(s, ref, user.id)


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
        local_id = numeric_id(ref[4:])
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
    external = [r for r in refs if ":" in r and r.partition(":")[0] in artist_page.COVER_CATALOGS]
    for record in external:
        source, ident = ref_parts(record)
        saved = await cache_get(f"{source}:album:{ident}", allow_expired=True) or {}
        name = name or saved.get("title")
        if url := saved.get("cover_small_url") or saved.get("cover_url"):
            return PictureOut(url=url, name=name)
    for record in external:
        try:
            album = await release_records.get_album(record)
        except HTTPException as e:
            log.debug("catalog picture %s skipped: %s", record, e.detail)
            continue
        name = name or album.title
        if url := album.cover_small_url or album.cover_url:
            return PictureOut(url=url, name=name)
    return PictureOut(url=fallback, name=name)


async def _album_response(s: AsyncSession, ref: str, user_id: int,
                          progress: SourceProgress | None = None) -> AlbumOut:
    a, group, registered, refs = await release_records.release_record(s, ref, progress=progress)
    if registered:
        count = len(await registry.editions(s, registered))
        if count > 1:
            out = (await annotate_albums(s, [a], user_id))[0]
            return release_editions.edition_out(out, registered, refs, count)
    if group:
        links = [ServiceLinkOut(service=CATALOG_SERVICES[b.source], url=release_records.ALBUM_URLS[b.source].format(b.id))
                 for b in sorted(group, key=lambda b: b.ref != a.ref) if b.source in release_records.ALBUM_URLS]
    else:
        links = await release_records.album_links(a, progress) if a.source in release_records.ALBUM_URLS else []
    if not group and a.source != "sp" and a.tracks and svc.spotify is not None:
        spotify = next((link.url.rsplit("/", 1)[-1] for link in links if link.service == "spotify"), None)
        if spotify:
            try:
                linked = await tracked(progress, "sp", asyncio.wait_for(svc.spotify.album(spotify), release_records.TWIN_WAIT_S))
                a.tracks = [t.model_copy(update={"spotify_id": m.id, "spotify_plays": m.spotify_plays})
                            if (m := matched_track(t, linked.tracks or [])) else t for t in a.tracks]
            except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as error:
                log.info("Spotify album plays %s unavailable: %r", spotify, error)
    out = (await annotate_albums(s, [a], user_id))[0]
    local_id = (
        registered.album_id if registered and registered.album_id is not None
        else out.library_album_id or (numeric_id(ref[4:]) if ref.startswith("lib:") else None)
    )
    row = await registry.opened(s, a, refs, local_id)
    out.release_id = row.id
    out.found_in = release_records.album_sources(group)
    out.links = links
    return out


@router.get("/album/{ref}/editions", response_model=list[AlbumEditionOut])
async def album_editions(ref: str, compare_with: int | None = None, user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    row = await registry.by_address(s, ref)
    root = await registry.primary(s, row) if row else await release_editions.registered_edition(s, ref, user.id)
    members = await registry.editions(s, root)
    refs = await registry.edition_refs(s, [member.id for member in members])
    attached = await release_links.links(s, [member.id for member in members])
    original = await registry.by_address(s, str(compare_with)) if compare_with is not None else root
    base_tracks = release_links.edition_snapshot(original).tracks if original and original.album_json else None
    compare_album = await registry.combined_edition(s, await registry.editions(s, original), include_attached=False) \
        if compare_with is not None and original and original.album_json else None
    snapshots = await corrections.albums(s, [release_links.edition_snapshot(member) for member in members])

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
            sources=release_editions.edition_sources(refs.get(member.id, [])),
            links=release_editions.edition_links(refs.get(member.id, [])),
            tracks=[AlbumEditionTrackOut(title=t.title, duration_s=t.duration_s, disc_no=t.disc_no, track_no=t.track_no,
                                         additional=(t.ref in linked and linked[t.ref].relation == "version")
                                         if linked is not None else (bool(proposed.get(t.ref)) if proposed else bool(base_tracks and j not in matching)))
                    for j, t in enumerate(tracks)],
        ))
    return out


class ReleaseIdOut(Schema):
    release_id: int  # the release it went into


@router.post("/album/{ref}/editions")
async def add_album_edition(ref: str, body: AlbumEditionIn, user: User = Depends(require_perm("edit_metadata")),
                            s: AsyncSession = Depends(get_session, scope="function")) -> ReleaseIdOut:
    target = await release_editions.registered_edition(s, ref, user.id)
    source = await registry.by_address(s, body.source_ref)
    if source is None or source.edition_of_id is None:
        source = await release_editions.registered_edition(s, body.source_ref, user.id)
    target_id, undo = await release_editions.merge_release_editions(s, user, target.id, source.id)
    if "library" in undo:
        await _after_edit(s, user, undo["album_id"])
    return ReleaseIdOut(release_id=target_id)


@router.put("/album/{ref}/cover", response_model=LibAlbumOut)
async def put_catalog_cover(ref: str, file: UploadFile = File(...), source: str = Form("upload"),
                            user: User = Depends(require_perm("edit_artwork")), s: AsyncSession = Depends(get_session, scope="function")):
    """Keep the listener's cover in the library's record of this release, even before its files arrive."""
    data = await read_cover_upload(file)
    release, local = await release_editions.editable_release(s, ref)
    if local is None:
        try:
            await asyncio.to_thread(tagger.prepare_cover, data)
        except ValueError as e:
            raise HTTPException(400, "Не удалось прочитать картинку") from e
        await lock_library(s)
        local = await get_or_create_album(s, release_editions.release_spec(release, user))
        await s.commit()
    return await save_album_cover(s, user, local, data, {"source": "search" if source == "search" else "upload"})
