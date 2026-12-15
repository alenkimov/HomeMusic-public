"""Periodic maintenance: DB backup, trash/staging cleanup, cache purge, provider smoke test (NFR-5, NFR-6)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts import purge_email_codes
from app.backup import service as backup
from app.catalog.cache import cache_purge_expired
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.jobs.queue import notify
from app.library import acoustic, catalog_tracks, trash, upgrade
from app.library.editor import purge_trash
from app.library.uploads import purge_stale
from app.models.base import utcnow
from app.models.downloads import DownloadItem
from app.models.system import Job
from app.providers.base import TrackQuery
from app.services import svc
from app.tidy import scan as tidy

log = logging.getLogger(__name__)


async def smoke_test_providers() -> dict[str, str]:
    """Search a well-known track on every provider; a parser that returns nothing means the layout changed."""

    q = TrackQuery(artist="Кино", title="Группа крови")
    out: dict[str, str] = {}
    for name, p in svc.providers.items():
        try:
            res = await p.search(q, limit=5)
            out[name] = f"ok ({len(res)})" if res else "EMPTY — возможно, сменилась вёрстка"
        except (*EXTERNAL_ERRORS, ValueError, RuntimeError) as e:
            out[name] = f"error: {e!r}"[:200]
    bad = {k: v for k, v in out.items() if not v.startswith("ok")}
    (log.warning if bad else log.info)("provider smoke test: %s", out)
    return out


JOBS_KEEP_DAYS = 7
JOBS_PURGE_BATCH = 10_000


async def purge_old_jobs(days: int = JOBS_KEEP_DAYS) -> int:
    """Remove completed jobs older than `days` in bounded batches so the `jobs` table stays compact."""
    cutoff = utcnow() - timedelta(days=days)
    total = 0
    for _ in range(50):
        async with session_scope() as s:
            sub = select(Job.id).where(Job.status == "done", Job.updated_at < cutoff).limit(JOBS_PURGE_BATCH)
            r = await s.execute(delete(Job).where(Job.id.in_(sub)))
            deleted = int(getattr(r, "rowcount", 0) or 0)
        total += deleted
        if deleted < JOBS_PURGE_BATCH:
            break
        await asyncio.sleep(0.05)
    return total


async def download_status_counts(s: AsyncSession, statuses: Sequence[str]) -> dict[str, int]:
    rows = await s.execute(
        select(DownloadItem.status, func.count())
        .where(DownloadItem.status.in_(statuses))
        .group_by(DownloadItem.status)
    )
    return {str(status): int(cnt) for status, cnt in rows.all()}


async def run_daily() -> None:
    cfg = get_settings().cfg
    try:
        path = await asyncio.to_thread(backup.backup_hub_db)
        log.info("hub db backup: %s", path)
        async with session_scope() as s:  # and off the server, where Google Drive is connected
            if (await backup.state(s)).get("token"):
                await backup.request(s)
        notify()
    except Exception:
        log.exception("hub db backup failed")
    try:
        n = await asyncio.to_thread(purge_trash, cfg.library.trash_days)
        async with session_scope() as s:  # what was written down of the tracks stirred out with those files
            await trash.purge(s, cfg.library.trash_days)
        async with session_scope() as s:  # tracks made before a track kept the catalog's record of it
            await catalog_tracks.fill_catalog(s, limit=200)
        async with session_scope() as s:  # files that were there before a file kept the picture of its sound
            await acoustic.fill(s, limit=400)
        async with session_scope() as s:  # files found for a weak one that nobody said anything about
            await upgrade.purge(s)
        async with session_scope() as s:  # «Наведение порядка» looks through the library after the night's work
            await tidy.request(s)
        notify()
        m = await asyncio.to_thread(purge_stale)
        c = await cache_purge_expired()
        e = await purge_email_codes()
        j = await purge_old_jobs()
        log.info(
            "housekeeping: trash dirs %s, stale uploads %s, cache rows %s, email codes %s, old jobs %s removed",
            n, m, c, e, j,
        )
    except Exception:
        log.exception("housekeeping failed")
    await smoke_test_providers()


async def scheduler_loop() -> None:
    """Runs `run_daily` at cfg.library.backup_hour local time every day."""
    hour = get_settings().cfg.library.backup_hour
    while True:
        now = datetime.now()
        nxt = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        await run_daily()
