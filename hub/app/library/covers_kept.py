"""The pictures an album or a track has been met with, and the one it shows (★).

An album is met with a picture by every catalog that has the release, by its files, by a search for one, by an
upload; a track — by every release it came out on (a single's picture, then the album's), by its file. One picture
is one variant however many places gave it: two that are one picture however sized and compressed (`same_picture`)
are kept once, the better of them (more pixels, then more bytes), with both places said (`sources`).

The main one is the album's cover (its `cover.jpg` and its files' picture); of a track, its own picture — a track
with no main one shows its album's («Как у альбома»). Whatever sets a cover (`edits.set_album_cover`,
`edits.set_track_cover`) keeps it here as the main one; `gather_*` look for the others when the window is opened.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import covers
from app.catalog import release_matches
from app.catalog.models import CatalogAlbum, CatalogNotFound
from app.catalog.release_matches import pixels, same_picture
from app.config import get_settings
from app.errors import EXTERNAL_ERRORS
from app.library.artwork import cover_info
from app.models.base import utcnow
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.library import Album, CoverVariant, Track, TrackCatalogRef, TrackCover
from app.services import svc

log = logging.getLogger(__name__)

# a catalog's name of itself, as a variant says where it was met
SOURCE = {"sp": "spotify", "am": "applemusic", "dz": "deezer", "ym": "yandex", "hm": "hitmoz"}


def _dir() -> Path:
    return get_settings().data_dir / "covers" / "variants"


def path_of(v: CoverVariant) -> Path:
    return _dir() / f"{v.sha}.jpg"


def _keep(data: bytes) -> str:
    sha = hashlib.sha256(data).hexdigest()
    p = _dir() / f"{sha}.jpg"
    if not p.is_file():
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(p)
    return sha


def _better(info: dict, v: CoverVariant) -> bool:
    return (info["w"] * info["h"], info["size"]) > (v.width * v.height, v.size)


async def listed(s: AsyncSession, subject_type: str, subject_id: int) -> list[CoverVariant]:
    """The main one first, then the larger."""
    rows = (await s.execute(select(CoverVariant).where(
        CoverVariant.subject_type == subject_type, CoverVariant.subject_id == subject_id))).scalars().all()
    return sorted(rows, key=lambda v: (not v.main, -(v.width * v.height), v.id))


async def add(s: AsyncSession, subject_type: str, subject_id: int, data: bytes, source: dict[str, Any] | None, *,
              main: bool = False, user_id: int | None = None) -> CoverVariant | None:
    """Keep a picture of the album or the track: one it has already (the same picture) is that variant — the better
    of the two kept, the place said (`source` None: a variant chosen again, no new place). `main`: it is the one
    shown now. None: not a picture."""
    info = await asyncio.to_thread(cover_info, data)
    if not info or not info.get("w") or not info.get("h"):
        return None
    try:
        small = await asyncio.to_thread(pixels, data)
    except (OSError, ValueError) as e:
        log.info("covers: a picture of %s %s not read: %r", subject_type, subject_id, e)
        return None
    have = await listed(s, subject_type, subject_id)
    v = next((x for x in have if same_picture(x.pixels, small)), None)
    if v is None:
        sha = await asyncio.to_thread(_keep, data)
        v = CoverVariant(subject_type=subject_type, subject_id=subject_id, sha=sha, width=info["w"], height=info["h"],
                         size=info["size"], pixels=small, sources=[source] if source else [], added_by=user_id,
                         added_at=utcnow())
        s.add(v)
    else:
        if _better(info, v):
            v.sha = await asyncio.to_thread(_keep, data)
            v.width, v.height, v.size, v.pixels = info["w"], info["h"], info["size"], small
        if source and source not in v.sources:
            v.sources = [*v.sources, source]
    if main:
        await s.execute(update(CoverVariant).where(
            CoverVariant.subject_type == subject_type, CoverVariant.subject_id == subject_id).values(main=False))
        v.main = True
    await s.flush()
    return v


async def unmain(s: AsyncSession, subject_type: str, subject_id: int) -> None:
    """No main one any more (a track that shows its album's picture again)."""
    await s.execute(update(CoverVariant).where(
        CoverVariant.subject_type == subject_type, CoverVariant.subject_id == subject_id).values(main=False))


def _read_if_file(p: Path) -> bytes | None:
    return p.read_bytes() if p.is_file() else None


async def image(v: CoverVariant) -> bytes | None:
    return await asyncio.to_thread(_read_if_file, path_of(v))


async def _fetch(url: str | None) -> bytes | None:
    if not url:
        return None
    try:
        return await covers.fetch_cover(url)
    except EXTERNAL_ERRORS as e:  # a catalog away: looked for again next time
        log.info("covers: %s not got: %r", url, e)
        return None


async def gather_album(s: AsyncSession, album: Album, current: bytes | None) -> None:
    """The album's pictures: the one it shows (kept as the main one when nothing is kept yet) and every catalog's
    of its release."""

    if current and not await listed(s, "album", album.id):
        await add(s, "album", album.id, current, {"source": "file"}, main=True)
    rows = (await s.execute(select(CatalogRelease.album_json, CatalogReleaseRef.ref)
                            .join(CatalogReleaseRef, CatalogReleaseRef.release_id == CatalogRelease.id, isouter=True)
                            .where(CatalogRelease.album_id == album.id))).all()
    refs = {ref for _, ref in rows if ref}
    if album.deezer_album_id:
        refs.add(f"dz:{album.deezer_album_id}")
    found: dict[str, CatalogAlbum] = {}
    for kept, _ in rows:
        if kept:
            a = CatalogAlbum.model_validate(kept)
            found.setdefault(a.ref, a)
    for group in (await release_matches.groups_for(s, list(refs))).values():
        for a in group:
            found[a.ref] = a
    for a in found.values():
        if a.ref.startswith("lib:"):
            continue
        if data := await _fetch(a.cover_url):
            await add(s, "album", album.id, data, {"source": SOURCE.get(a.source, a.source), "release": a.title})


async def gather_track(s: AsyncSession, track: Track, own: bytes | None) -> None:
    """The track's pictures: its own (kept as the main one when nothing is kept yet) and the picture of every
    release it came out on — a single's, an album's — as the catalogs that know the recording say."""

    if own and not await listed(s, "track", track.id):
        await add(s, "track", track.id, own, {"source": "file"}, main=True)
    refs = set((await s.execute(select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id == track.id))).scalars())
    for r in (track.ref, (track.catalog or {}).get("ref")):
        if r and r.partition(":")[0] in SOURCE:
            refs.add(r)
    for ref in sorted(refs):
        try:
            c = await svc.track(ref)
        except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:
            log.info("covers: %s of track %s not got: %r", ref, track.id, e)
            continue
        if data := await _fetch(c.cover_url):
            await add(s, "track", track.id, data, {"source": SOURCE.get(c.source, c.source), "release": c.album_title or c.title})


async def drop(s: AsyncSession, v: CoverVariant) -> None:
    """Forget a variant (not the main one): its picture leaves the disk where no other variant has it."""
    if v.main:
        raise ValueError("Главную обложку не убрать — сначала выберите другую")
    sha = v.sha
    await s.delete(v)
    await s.flush()
    if not await s.scalar(select(CoverVariant.id).where(CoverVariant.sha == sha).limit(1)):
        path = _dir() / f"{sha}.jpg"
        await asyncio.to_thread(path.unlink, True)


async def track_cover_key(s: AsyncSession, track_id: int) -> str | None:
    """What the track's own cover is kept by; none: the track shows its album's."""
    return (await s.execute(select(Track.cover_key).where(Track.id == track_id))).scalar_one_or_none()


async def track_cover(s: AsyncSession, track_id: int) -> bytes | None:
    return (await s.execute(select(TrackCover.image).where(TrackCover.track_id == track_id))).scalar_one_or_none()


async def keep_track_cover(s: AsyncSession, track: Track, image: bytes | None, prepared: bytes | None,
                           source: dict[str, Any] | None, user_id: int | None) -> None:
    if image is not None:
        await add(s, "track", track.id, image, source, main=True, user_id=user_id)
    else:
        await unmain(s, "track", track.id)
    await s.execute(delete(TrackCover).where(TrackCover.track_id == track.id))
    track.cover_key = secrets.token_hex(4) if prepared is not None else None
    if prepared is not None:
        s.add(TrackCover(track_id=track.id, image=prepared))
