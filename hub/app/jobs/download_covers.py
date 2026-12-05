"""Album covers a download owes: asked of the catalog again until the album has one."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.covers import fetch_cover
from app.db import session_scope
from app.jobs.queue import enqueue, handler, notify
from app.jobs.scan_schedule import enqueue_scan
from app.library import editor
from app.models.library import Album
from app.models.system import Job


async def owe_cover(s: AsyncSession, album_id: int, url: str) -> None:
    """The album is to have the catalog's picture `url`, and the catalog did not give it just now: it is asked for
    again later, and put on the album when it comes (`handle_album_cover`)."""
    await enqueue(s, "album_cover", {"album_id": album_id, "url": url}, max_attempts=12)


async def owe_missing_covers() -> int:
    """The albums of the library with no picture though a track of theirs has the catalog's (its download did not
    get it then, and nothing asked again): the picture is asked for again (`owe_cover`). At the worker's start; an
    album already owed one is left to it."""
    from sqlalchemy import text

    async with session_scope() as s:
        rows = (await s.execute(text("""
            SELECT DISTINCT ON (a.id) a.id, coalesce(t.catalog->>'cover_url', t.catalog->>'cover_small_url')
            FROM albums a JOIN tracks t ON t.album_id = a.id
            WHERE a.cover_path IS NULL AND t.cover_key IS NULL
              AND coalesce(t.catalog->>'cover_url', t.catalog->>'cover_small_url') IS NOT NULL
              AND EXISTS (SELECT 1 FROM track_files f WHERE f.track_id = t.id)
              AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.kind = 'album_cover' AND j.status IN ('queued', 'running')
                              AND (j.payload_json->>'album_id')::int = a.id)
            ORDER BY a.id, t.id LIMIT 500"""))).all()
        for album_id, url in rows:
            await owe_cover(s, album_id, url)
        await s.commit()
    if rows:
        notify()
    return len(rows)


@handler("album_cover")
async def handle_album_cover(job: Job) -> None:
    url = str(job.payload_json["url"])
    cover = await fetch_cover(url)
    if cover is None:
        raise RuntimeError("каталог пока не отдаёт обложку")
    async with session_scope() as s:
        album = await s.get(Album, int(job.payload_json["album_id"]))
        if album is None:
            return
        await editor.set_album_cover(s, album, cover)
        await enqueue_scan(s)
    notify()
