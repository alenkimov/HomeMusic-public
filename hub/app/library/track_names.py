"""What else a track is called (`TrackName`): the name it had before it was put right, what its file called it, one
a listener adds («Марафоны» for «Спорт»), and what the catalog calls it. The search reads them all
(`song_search.found`)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library.artists import key
from app.models.library import Track, TrackName


async def titles(s: AsyncSession, track: Track) -> list[dict[str, Any]]:
    """The other names of a track: the ones kept, and what the catalog calls it where that is not its name."""
    rows = (await s.execute(select(TrackName).where(TrackName.track_id == track.id).order_by(TrackName.id))).scalars().all()
    out = [{"id": r.id, "name": r.name, "source": r.source} for r in rows if r.key != key(track.title)]
    cat = (track.catalog or {}).get("title")
    if cat and key(cat) != key(track.title) and key(cat) not in {key(o["name"]) for o in out}:
        out.append({"id": None, "name": cat, "source": "catalog"})
    return out


async def add_title(s: AsyncSession, track: Track, name: str | None, source: str = "manual") -> bool:
    name = " ".join((name or "").split())
    if not name or key(name) == key(track.title):
        return False
    if (await s.execute(select(TrackName.id).where(TrackName.track_id == track.id, TrackName.key == key(name)))).first():
        return False
    s.add(TrackName(track_id=track.id, name=name, key=key(name), source=source))
    await s.flush()
    return True


async def drop_title(s: AsyncSession, track: Track, name_id: int) -> None:
    await s.execute(delete(TrackName).where(TrackName.track_id == track.id, TrackName.id == name_id))


async def renamed(s: AsyncSession, track: Track, was: str | None) -> None:
    """The track was given another name: the one it had is kept among the others, the new one is not one of them."""
    await s.execute(delete(TrackName).where(TrackName.track_id == track.id, TrackName.key == key(track.title)))
    await add_title(s, track, was, "renamed")
