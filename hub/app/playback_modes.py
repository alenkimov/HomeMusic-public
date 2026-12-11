"""Per-list shuffle preferences (`off` / `on` / `smart`) stored per user and synced across devices."""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.events import bus
from app.models.base import utcnow
from app.models.playlists import ListShuffleMode, ShuffleMode


def clean_key(raw: str) -> str:
    key = raw.strip()
    if not key or len(key) > 128 or any(ch.isspace() for ch in key):
        raise ValueError("Некорректный ключ списка")
    return key


async def all_modes(s: AsyncSession, user_id: int) -> dict[str, ShuffleMode]:
    """Every non-default (`on` / `smart`) list shuffle preference of this user."""
    rows = (await s.execute(
        select(ListShuffleMode.list_key, ListShuffleMode.mode)
        .where(ListShuffleMode.user_id == user_id)
    )).all()
    return {key: mode for key, mode in rows if mode in ("on", "smart")}


async def set_mode(s: AsyncSession, user_id: int, list_key: str, mode: ShuffleMode) -> tuple[str, ShuffleMode]:
    key = clean_key(list_key)
    if mode == "off":
        await s.execute(
            delete(ListShuffleMode).where(ListShuffleMode.user_id == user_id, ListShuffleMode.list_key == key)
        )
        return key, "off"
    now = utcnow()
    stmt = insert(ListShuffleMode).values(user_id=user_id, list_key=key, mode=mode, updated_at=now)
    stmt = stmt.on_conflict_do_update(
        index_elements=[ListShuffleMode.user_id, ListShuffleMode.list_key],
        set_={"mode": mode, "updated_at": now},
    )
    await s.execute(stmt)
    return key, mode


def publish(user_id: int, list_key: str, mode: ShuffleMode) -> None:
    bus.publish(user_id, "shuffle_mode", {"list_key": list_key, "mode": mode})
