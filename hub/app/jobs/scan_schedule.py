"""When Navidrome is to scan the library: one scan pending at a time, files that come in the background gathered
for it, a change by hand bringing it forward."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.queue import enqueue
from app.models.base import utcnow
from app.models.system import Job
from app.net import in_background

BACKGROUND_SCAN_DELAY_S = 300


BACKGROUND_SCAN_PRIORITY = -5


SCAN_SCHEDULE_LOCK = 7013426


async def enqueue_scan(s: AsyncSession, *, retry_pass: int = 0, retry_priority: int = 0) -> None:
    """Batch background files from the first arrival and bring the pending scan forward for manual changes."""
    background = in_background()
    priority = retry_priority if retry_pass else BACKGROUND_SCAN_PRIORITY if background else 0
    delay = 10 if retry_pass else BACKGROUND_SCAN_DELAY_S if background else 1

    # Concurrent writers share one pending scan. The worker skips this row while its schedule is being updated.
    await s.execute(select(func.pg_advisory_xact_lock(SCAN_SCHEDULE_LOCK)))
    pending = await s.scalar(select(Job).where(Job.kind == "nd_scan", Job.status == "queued")
                             .order_by(Job.run_after, Job.id).limit(1).with_for_update())
    if pending is None:
        await enqueue(s, "nd_scan", {"pass": retry_pass}, delay_s=delay, priority=priority)
        return

    pending.run_after = min(pending.run_after, utcnow() + timedelta(seconds=delay))
    pending.priority = max(pending.priority, priority)
    if not retry_pass and (pending.payload_json or {}).get("pass"):
        pending.payload_json = {"pass": 0}
