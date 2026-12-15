"""Per-listener library shortcuts (pins and non-album likes) backed by `library_marks`."""

from __future__ import annotations

from datetime import timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounts import User
from app.models.base import utcnow
from app.models.playlists import LibraryMark


async def list_for_user(s: AsyncSession, user_id: int) -> list[LibraryMark]:
    return list(await s.scalars(
        select(LibraryMark)
        .where(LibraryMark.user_id == user_id)
        .order_by(LibraryMark.pinned_at.desc().nulls_last(), LibraryMark.path)
    ))


async def lock_user(s: AsyncSession, user_id: int) -> None:
    await s.execute(select(User.id).where(User.id == user_id).with_for_update())


async def pinned_count(s: AsyncSession, user_id: int, kind: Literal["album", "playlist"]) -> int:
    return int(await s.scalar(
        select(func.count()).select_from(LibraryMark).where(
            LibraryMark.user_id == user_id,
            LibraryMark.kind == kind,
            LibraryMark.pinned_at.is_not(None),
        )
    ) or 0)


async def pinned_for_user(s: AsyncSession, user_id: int, kind: Literal["album", "playlist"]) -> list[LibraryMark]:
    return list(await s.scalars(
        select(LibraryMark)
        .where(
            LibraryMark.user_id == user_id,
            LibraryMark.kind == kind,
            LibraryMark.pinned_at.is_not(None),
        )
        .order_by(LibraryMark.pinned_at.desc(), LibraryMark.path)
    ))


def apply_pin_order(pins: dict[str, LibraryMark], paths: list[str]) -> None:
    now = utcnow()
    for i, path in enumerate(paths):
        pins[path].pinned_at = now - timedelta(microseconds=i)
