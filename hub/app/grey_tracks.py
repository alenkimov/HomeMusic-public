"""Background verified autofill for grey tracks (tracks in the library/playlists with no audio file yet).

Queues at most a couple of low-priority downloads at a time with `verify_strict=True`, so a candidate file is only
accepted when acoustically verified against the catalog's 30s preview or by multi-source consensus (>= 2 providers).
Unverified attempts are quietly cancelled without cluttering «Требуют внимания».
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app import activity, background_policy
from app.db import session_scope
from app.jobs.download_items import IN_WORK
from app.jobs.queue import enqueue, notify
from app.library import acoustic
from app.models.accounts import User
from app.models.base import utcnow
from app.models.downloads import DownloadBatch, DownloadItem
from app.models.library import Track, TrackFile
from app.models.playlists import PlaylistItem
from app.models.system import AppSetting

log = logging.getLogger(__name__)

SETTING_KEY = "grey_autofill"
RETRY_AFTER = timedelta(days=30)
MAX_ACTIVE = 1  # concurrent/queued grey-track downloads at a time
BATCH_LIMIT = 1
PRIORITY = -15  # below user downloads, imports, and tidy


async def queue_batch(limit: int = BATCH_LIMIT) -> int:
    """Enqueue up to `limit` grey tracks for strict-verified download. Returns how many were queued."""
    if not acoustic.available():
        return 0
    now = utcnow()
    async with session_scope() as s:
        setting = await s.get(AppSetting, SETTING_KEY)
        if setting is not None and isinstance(setting.value_json, dict) and setting.value_json.get("enabled") is False:
            return 0

        # Do not pile up if grey downloads are still running/queued.
        active = int(await s.scalar(
            select(func.count(DownloadItem.id))
            .join(DownloadBatch, DownloadBatch.id == DownloadItem.batch_id)
            .where(DownloadBatch.origin == "grey", DownloadItem.status.in_(("queued", *IN_WORK)))
        ) or 0)
        slots = min(limit, max(0, MAX_ACTIVE - active))
        if slots <= 0:
            return 0

        owner_id = await s.scalar(select(User.id).where(User.is_admin.is_(True)).order_by(User.id.asc()).limit(1))
        if owner_id is None:
            owner_id = await s.scalar(select(User.id).order_by(User.id.asc()).limit(1))
        if owner_id is None:
            return 0

        has_main_file = exists(select(TrackFile.id).where(TrackFile.track_id == Track.id, TrackFile.main.is_(True)))
        in_playlist = exists(select(PlaylistItem.id).where(PlaylistItem.track_id == Track.id))
        in_queue = exists(
            select(DownloadItem.id).where(
                DownloadItem.track_id == Track.id,
                DownloadItem.status.in_(("queued", *IN_WORK)),
            )
        )
        due = or_(Track.grey_checked_at.is_(None), Track.grey_checked_at <= now - RETRY_AFTER)

        rows = list((await s.execute(
            select(Track)
            .where(
                ~has_main_file,
                ~in_queue,
                due,
                Track.artist != "",
                Track.title != "",
                Track.ref.is_not(None),
            )
            .order_by(in_playlist.desc(), Track.grey_checked_at.asc().nulls_first(), Track.id.desc())
            .limit(slots)
        )).scalars())
        if not rows:
            return 0

        batch = DownloadBatch(user_id=owner_id, origin="grey", title="Автопоиск для серых треков")
        s.add(batch)
        await s.flush()

        queued = 0
        for track in rows:
            cat = track.catalog if isinstance(track.catalog, dict) else {}
            meta: dict[str, object] = {
                "track_id": track.id,
                "track_ref": track.ref,
                "artist": track.artist,
                "title": track.title,
                "album": track.album,
                "album_artist": track.album_artist,
                "year": track.year,
                "duration_s": track.duration_s,
                "isrc": track.isrc,
                "explicit": track.explicit,
                "cover_url": cat.get("cover_url"),
                "preview_url": cat.get("preview_url"),
                "album_ref": cat.get("album_ref"),
            }
            query: dict[str, object] = {
                "artist": track.artist,
                "title": track.title,
                "album": track.album,
                "duration_s": track.duration_s,
                "isrc": track.isrc,
                "explicit": track.explicit,
            }
            item = DownloadItem(
                batch_id=batch.id,
                user_id=track.created_by or owner_id,
                query_json={"query": query, "meta": meta, "quiet": True, "verify_strict": True},
                status="queued",
                track_id=track.id,
                hidden=True,
            )
            s.add(item)
            await s.flush()
            await enqueue(s, "download_item", {"item_id": item.id}, priority=PRIORITY, max_attempts=1)
            track.grey_checked_at = now
            queued += 1
    if queued:
        notify()
        log.info("grey_tracks: queued %s grey track(s) for verified download", queued)
    return queued


async def loop() -> None:
    """Gentle background loop trying a grey track with wide spacing and schedule awareness."""
    await asyncio.sleep(90)
    while True:
        if await background_policy.sleep_until_allowed() is None:
            continue
        delay = 900 if activity.listening() else 600
        try:
            await queue_batch()
        except (OSError, RuntimeError, ValueError, SQLAlchemyError):
            log.exception("grey_tracks loop failed")
            delay = 900
        await asyncio.sleep(delay)
