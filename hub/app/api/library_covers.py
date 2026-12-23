"""Own library: the covers of albums and tracks, and the variants a cover was chosen from."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import RedirectResponse, Response
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app import covers
from app.api.library import _after_edit, _album, _cover_bytes, _track, album_out
from app.api.schemas.library import LibAlbumOut, TrackEditOut
from app.auth import current_user, require_perm
from app.db import get_session
from app.library import albums, covers_kept, edits, tagger
from app.library.artwork import album_cover_url
from app.library.importer import album_reldir
from app.library.layout import library_abs
from app.models.accounts import User
from app.models.library import Album, CoverVariant
from app.schema import Schema

router = APIRouter(tags=["library"])


@router.put("/api/library/albums/{album_id}/cover", response_model=LibAlbumOut)
async def put_cover(album_id: int, file: UploadFile = File(...), source: str = Form("upload"),
                    user: User = Depends(require_perm("edit_artwork")), s: AsyncSession = Depends(get_session, scope="function")):
    """The album's cover: uploaded (`source` «upload») or found by the search («search»)."""
    a = await _album(s, album_id)
    return await save_album_cover(s, user, a, await read_cover_upload(file), _how(source))


def _how(source: str) -> dict[str, str]:
    return {"source": "search" if source == "search" else "upload"}


async def read_cover_upload(file: UploadFile) -> bytes:
    data = await file.read(20 * 1024 * 1024 + 1)
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(413, "Картинка слишком большая")
    return data


async def save_album_cover(s: AsyncSession, user: User, a: Album, data: bytes,
                           source: dict[str, str] | None = None) -> LibAlbumOut:
    try:
        await edits.set_album_cover(s, user, a, data, source or {"source": "upload"})
    except (ValueError, OSError, Image.DecompressionBombError) as e:
        raise HTTPException(400, f"Не удалось прочитать картинку: {e}") from e
    await _after_edit(s, user, a.id)
    return await album_out(s, a, user, with_tracks=True)


def _file_key(path) -> str | None:
    if not path.is_file():
        return None
    return f"{path}:{path.stat().st_mtime_ns}"


@router.get("/api/library/albums/{album_id}/cover", response_class=Response)
async def get_cover(album_id: int, size: int | None = Query(None, ge=32, le=1000), v: str | None = None,
                    user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """The album's picture (`size`: a copy for a list, made once and kept). Its address names its version (`v`, the
    album's last change): such an address is the same picture for good, and a browser keeps it so."""
    a = await s.get(Album, album_id)  # a picture is shown wherever the album is, to anybody
    if a is None:
        raise HTTPException(404, "Альбом не найден")
    p = library_abs(album_reldir(a)) / "cover.jpg"
    if key := await asyncio.to_thread(_file_key, p):

        async def load() -> bytes | None:
            return await asyncio.to_thread(p.read_bytes)

        data = await (covers.sized(key, size, load) if size else load())
        if data is not None:
            return Response(data, media_type="image/jpeg", headers={"Cache-Control": _FOR_GOOD if v else "private, max-age=3600"})
    for t in await albums.tracks_with_file(s, a):
        if not t.path:
            continue
        f = library_abs(t.path)
        key = await asyncio.to_thread(_file_key, f)
        if key is None:
            continue

        async def load_embedded(path=f) -> bytes | None:
            return await asyncio.to_thread(tagger.read_cover, path)

        data = await (covers.sized(key, size, load_embedded) if size else load_embedded())
        if data is not None:
            return Response(data, media_type="image/jpeg", headers={"Cache-Control": _FOR_GOOD if v else "private, max-age=3600"})
    if (fallback := await albums.catalog_cover_url(s, a.id)) and fallback.startswith(("http://", "https://")):
        return RedirectResponse(fallback, status_code=302, headers={"Cache-Control": "private, max-age=3600"})
    raise HTTPException(404, "Нет обложки")


_FOR_GOOD = "private, max-age=31536000, immutable"


@router.put("/api/library/tracks/{track_id}/cover", response_model=TrackEditOut)
async def put_track_cover(track_id: int, file: UploadFile = File(...), source: str = Form("upload"),
                          user: User = Depends(require_perm("edit_artwork")), s: AsyncSession = Depends(get_session, scope="function")):
    """The track's own cover, for everyone: where the album's picture is not its."""
    t = await _track(s, track_id)
    data = await read_cover_upload(file)
    try:
        await edits.set_track_cover(s, user, t, data, _how(source))
    except (ValueError, OSError, Image.DecompressionBombError) as e:
        raise HTTPException(400, f"Не удалось прочитать картинку: {e}") from e
    await _after_edit(s, user, t.album_id)
    return await edits.info(s, t)


@router.delete("/api/library/tracks/{track_id}/cover", response_model=TrackEditOut)
async def delete_track_cover(track_id: int, user: User = Depends(require_perm("edit_artwork")),
                             s: AsyncSession = Depends(get_session, scope="function")):
    """No cover of its own any more: the album's again."""
    t = await _track(s, track_id)
    await edits.set_track_cover(s, user, t, None)
    await _after_edit(s, user, t.album_id)
    return await edits.info(s, t)


class CoverSourceOut(Schema):
    """A place a picture was met: the service, and the release it came with."""

    source: str
    release: str | None = None


class CoverVariantOut(Schema):
    id: int
    url: str
    width: int
    height: int
    size: int
    sources: list[CoverSourceOut]
    main: bool


class CoversOut(Schema):
    """The pictures of an album or a track, the main one (★) first. A track with no main one shows its album's."""
    variants: list[CoverVariantOut]
    album_id: int | None = None  # of a track: its album, whose picture it shows when it has none of its own
    album_cover_url: str | None = None
    follows_album: bool = False


def _variant_out(v: Any) -> CoverVariantOut:
    return CoverVariantOut(id=v.id, url=f"/api/library/covers/{v.id}/image?v={v.sha[:8]}", width=v.width,
                           height=v.height, size=v.size, sources=list(v.sources or []), main=v.main)


async def _covers_out(s: AsyncSession, subject_type: str, subject: Any) -> CoversOut:
    rows = await covers_kept.listed(s, subject_type, subject.id)
    out = CoversOut(variants=[_variant_out(v) for v in rows])
    if subject_type == "track":
        album = await s.get(Album, subject.album_id) if subject.album_id else None
        out.album_id = album.id if album else None
        out.album_cover_url = album_cover_url(album) if album else None
        out.follows_album = not any(v.main for v in rows)
    return out


async def _cover_subject(s: AsyncSession, album_id: int | None, track_id: int | None) -> tuple[str, Any]:
    if (album_id is None) == (track_id is None):
        raise HTTPException(422, "Укажи альбом или трек")
    return ("album", await _album(s, album_id)) if album_id is not None else ("track", await _track(s, track_id))


@router.get("/api/library/covers", response_model=CoversOut)
async def covers_of(album_id: int | None = None, track_id: int | None = None, user: User = Depends(current_user),
                    s: AsyncSession = Depends(get_session, scope="function")):
    """The pictures an album or a track has been met with — looked for in its catalogs' releases now (each picture
    got once, kept on the Hub's disk), the same picture of two places kept once, the better of them."""

    kind, subject = await _cover_subject(s, album_id, track_id)
    if kind == "album":
        await covers_kept.gather_album(s, subject, await _cover_bytes(s, subject))
    else:
        await covers_kept.gather_track(s, subject, await covers_kept.track_cover(s, subject.id))
    await s.commit()
    return await _covers_out(s, kind, subject)


async def _variant(s: AsyncSession, variant_id: int) -> Any:
    v = await s.get(CoverVariant, variant_id)
    if v is None:
        raise HTTPException(404, "Обложка не найдена")
    return v


@router.post("/api/library/covers/{variant_id}/main", response_model=CoversOut)
async def cover_main(variant_id: int, user: User = Depends(require_perm("edit_artwork")),
                     s: AsyncSession = Depends(get_session, scope="function")):
    """★: this picture is the album's cover (in its files too), or the track's own."""

    v = await _variant(s, variant_id)
    data = await covers_kept.image(v)
    if data is None:
        raise HTTPException(404, "Картинки обложки нет на диске")
    if v.subject_type == "album":
        a = await _album(s, v.subject_id)
        await edits.set_album_cover(s, user, a, data)
        await _after_edit(s, user, a.id)
        return await _covers_out(s, "album", a)
    t = await _track(s, v.subject_id)
    await edits.set_track_cover(s, user, t, data)
    await _after_edit(s, user, t.album_id)
    return await _covers_out(s, "track", t)


@router.post("/api/library/covers/follow", response_model=CoversOut)
async def cover_follows_album(track_id: int, user: User = Depends(require_perm("edit_artwork")),
                              s: AsyncSession = Depends(get_session, scope="function")):
    """«Как у альбома»: the track shows its album's picture again; its own ones stay to choose from."""
    t = await _track(s, track_id)
    await edits.set_track_cover(s, user, t, None)
    await _after_edit(s, user, t.album_id)
    return await _covers_out(s, "track", t)


@router.delete("/api/library/covers/{variant_id}", response_model=CoversOut)
async def cover_drop(variant_id: int, user: User = Depends(require_perm("edit_artwork")),
                     s: AsyncSession = Depends(get_session, scope="function")):
    v = await _variant(s, variant_id)
    kind, subject_id = v.subject_type, v.subject_id
    try:
        await covers_kept.drop(s, v)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    await s.commit()
    subject = await (_album(s, subject_id) if kind == "album" else _track(s, subject_id))
    return await _covers_out(s, kind, subject)


@router.get("/api/library/covers/{variant_id}/image", response_class=Response)
async def cover_image(variant_id: int, size: int | None = Query(None, ge=32, le=1000), user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    v = await _variant(s, variant_id)

    async def load() -> bytes | None:
        return await covers_kept.image(v)
    data = await (covers.sized(f"variant:{v.sha}", size, load) if size else load())
    if data is None:
        raise HTTPException(404, "Нет картинки")
    return Response(data, media_type=covers.image_type(data), headers={"Cache-Control": _FOR_GOOD})


@router.get("/api/library/tracks/{track_id}/cover", response_class=Response)
async def get_track_cover(track_id: int, size: int | None = Query(None, ge=32, le=1000), user: User = Depends(current_user),
                          s: AsyncSession = Depends(get_session, scope="function")):
    key = await covers_kept.track_cover_key(s, track_id)
    if not key:
        raise HTTPException(404, "Нет обложки")

    async def load() -> bytes | None:
        return await covers_kept.track_cover(s, track_id)
    data = await (covers.sized(f"track:{track_id}:{key}", size, load) if size else load())
    if data is None:
        raise HTTPException(404, "Нет обложки")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": _FOR_GOOD})


@router.get("/api/covers", response_class=Response)
async def cover(url: str, user: User = Depends(current_user)):
    """A picture of a catalog or a service, by its address there: got once and kept on the Hub's disk (`app.covers`).
    Only the image CDNs it knows: the Hub is no way out to whatever a page names."""
    if not covers.allowed(url):
        raise HTTPException(400, "Не картинка каталога")
    data = await covers.fetch_cover(url)
    if data is None:
        raise HTTPException(404, "Каталог не отдал картинку", headers={"Cache-Control": "no-store"})
    return Response(data, media_type=covers.image_type(data), headers={"Cache-Control": _FOR_GOOD})
