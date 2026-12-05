"""The library written in an artist's name (app/library/artists.py `rewrite`): the rows and the files' tags."""

from __future__ import annotations

import logging

from sqlalchemy import select

from app.db import session_scope
from app.events import bus
from app.jobs.queue import handler, notify
from app.jobs.scan_schedule import enqueue_scan
from app.library import editor, name_cleanup
from app.library.editor import relocate_track
from app.models.artists import Artist
from app.models.library import Album, Track
from app.models.system import Job

log = logging.getLogger(__name__)


@handler("artist_rewrite")
async def handle_artist_rewrite(job: Job) -> None:
    user_id = job.payload_json.get("user_id")
    async with session_scope() as s:
        artist = await s.get(Artist, int(job.payload_json["artist_id"]))
        if artist is None:  # joined with another since: that one's own job writes the library
            return
        n = await editor.rewrite(s, artist, user_id)
        if n:
            await enqueue_scan(s)
        log.info("artist %s (%s): %s rows rewritten", artist.id, artist.name, n)
    if n:
        notify()
        if user_id:
            bus.publish(int(user_id), "library", {"kind": "changed", "album_id": None})


@handler("titles_clean")
async def handle_titles_clean(job: Job) -> None:
    """The library's names without the credits written into them (app/library/titles.py `apply`)."""

    user_id = job.payload_json.get("user_id")
    async with session_scope() as s:
        n = await name_cleanup.apply(s, user_id)
        if n:
            await enqueue_scan(s)
        log.info("titles: %s tracks cleaned", n)
    if n:
        notify()
        if user_id:
            bus.publish(int(user_id), "library", {"kind": "changed", "album_id": None})



@handler("tracks_retag")
async def handle_tracks_retag(job: Job) -> None:
    """The files of these tracks written again from their rows (the names, the album, the cover): after a change made
    to the rows alone — a migration that put names right."""

    ids = [int(x) for x in job.payload_json.get("track_ids") or []]
    n = 0
    async with session_scope() as s:
        for t in (await s.execute(select(Track).where(Track.id.in_(ids)))).scalars().all():
            album = await s.get(Album, t.album_id) if t.album_id else None
            if album is not None:
                await relocate_track(s, t, album, move=False)
                n += 1
        if n:
            await enqueue_scan(s)
    log.info("retag: %s of %s tracks written", n, len(ids))
    if n:
        notify()
