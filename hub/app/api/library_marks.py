"""Per-listener shortcuts. A pin never changes which tracks or releases are liked."""

import re
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists
from app.api.schemas.common import OkOut
from app.auth import current_user
from app.db import get_session
from app.events import bus
from app.models.accounts import User
from app.models.base import utcnow
from app.models.playlists import LibraryMark
from app.schema import Schema

router = APIRouter(prefix="/api/library/marks", tags=["library"])
PIN_LIMIT = 100


class LibraryMarkIn(Schema):
    path: str = Field(max_length=512)
    title: str = Field(min_length=1, max_length=512)
    artist: str = Field(default="", max_length=512)
    cover: str | None = Field(default=None, max_length=4096, pattern=r"^(?:https?://|/[^/])")
    action: Literal["pin", "like"]
    enabled: bool


class LibraryMarkOut(Schema):
    path: str
    title: str
    artist: str
    cover: str | None
    kind: Literal["album", "playlist"]
    liked: bool
    pinned: bool


def _target(path: str) -> tuple[Literal["album", "playlist"], int | None]:
    if re.fullmatch(r"/(?:lib/)?album/[^/?#\\\s]+", path):
        return "album", None
    if match := re.fullmatch(r"/playlist/([1-9][0-9]{0,9})", path):
        if int(match[1]) <= 2_147_483_647:
            return "playlist", int(match[1])
    if re.fullmatch(r"/(?:spotify/playlist/[A-Za-z0-9_-]+|mix(?:/[0-9]+)?|discoveries|auto/(?:top-month|top-year|top-all|forgotten))", path):
        return "playlist", None
    raise HTTPException(422, "Неизвестный альбом или плейлист")


@router.get("")
async def library_marks(user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")) -> list[LibraryMarkOut]:
    rows = await s.scalars(select(LibraryMark).where(LibraryMark.user_id == user.id)
                           .order_by(LibraryMark.pinned_at.desc().nulls_last(), LibraryMark.path))
    return [LibraryMarkOut(path=r.path, title=r.title, artist=r.artist, cover=r.cover, kind=r.kind,
                           liked=r.liked and r.playlist_id is None, pinned=r.pinned_at is not None)
            for r in rows if r.playlist_id is None or r.pinned_at is not None]


@router.put("")
async def set_library_mark(body: LibraryMarkIn, user: User = Depends(current_user),
                           s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    kind, pid = _target(body.path)
    if kind == "album" and body.action == "like":
        raise HTTPException(422, "Для альбомов используйте избранное")
    # Serialize both switches across devices. The limit applies only to a new pin of this kind.
    await s.execute(select(User.id).where(User.id == user.id).with_for_update())
    if pid is not None:
        playlist = await playlists.own(s, user.id, pid)
        if playlist is None or playlist.kind != playlists.USER:
            raise HTTPException(404, "Плейлист не найден")
        if body.action == "like" and body.enabled:
            raise HTTPException(422, "Этот плейлист уже в вашей библиотеке")
    row = await s.get(LibraryMark, (user.id, body.path))
    if row is None:
        if not body.enabled:
            return OkOut()
        row = LibraryMark(user_id=user.id, path=body.path, kind=kind, playlist_id=pid, liked=False)
    if body.action == "like":
        row.liked = body.enabled
    elif body.enabled and row.pinned_at is None:
        count = await s.scalar(select(func.count()).select_from(LibraryMark).where(
            LibraryMark.user_id == user.id, LibraryMark.kind == kind, LibraryMark.pinned_at.is_not(None)))
        if count is not None and count >= PIN_LIMIT:
            noun = "альбомов" if kind == "album" else "плейлистов"
            raise HTTPException(409, f"Можно закрепить до {PIN_LIMIT} {noun}. Сначала открепите один.")
        row.pinned_at = utcnow()
    elif not body.enabled:
        row.pinned_at = None
    if pid is not None:
        row.liked = False
    if row.liked or row.pinned_at:
        row.title, row.artist, row.cover = body.title, body.artist, body.cover
        s.add(row)
    else:
        await s.delete(row)
    await s.commit()
    bus.publish(user.id, "library_marks", {})
    return OkOut()


class PinOrder(Schema):
    kind: Literal["album", "playlist"]
    previous: list[str] = Field(max_length=PIN_LIMIT)
    paths: list[str] = Field(max_length=PIN_LIMIT)


@router.put("/order")
async def order_pins(body: PinOrder, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    await s.execute(select(User.id).where(User.id == user.id).with_for_update())
    rows = await s.scalars(select(LibraryMark).where(
        LibraryMark.user_id == user.id, LibraryMark.kind == body.kind, LibraryMark.pinned_at.is_not(None)
    ).order_by(LibraryMark.pinned_at.desc(), LibraryMark.path))
    pins = {row.path: row for row in rows}
    if list(pins) != body.previous:
        raise HTTPException(409, "Закрепления изменились на другом устройстве. Повторите перемещение.")
    if sorted(pins) != sorted(body.paths):
        raise HTTPException(422, "Можно перемещать только закреплённые элементы")
    now = utcnow()
    for i, path in enumerate(body.paths):
        pins[path].pinned_at = now - timedelta(microseconds=i)
    await s.commit()
    bus.publish(user.id, "library_marks", {})
    return OkOut()
