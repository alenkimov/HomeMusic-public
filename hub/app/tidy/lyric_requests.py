"""The texts queued to be read against their other sources (`app.tidy.lyric_sources` reads them): one queued job
gathers them."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.queue import enqueue, notify_after_commit
from app.models.system import Job

JOB = "tidy_lyric_sources"


PRIORITY = -20  # with the lyrics' own scan: the last of the background work


async def _lock(s: AsyncSession) -> None:
    await s.execute(select(func.pg_advisory_xact_lock(7013446)))


async def request(s: AsyncSession, track_ids: set[int]) -> None:
    """Queue these texts to be read against their other sources: into the queued job, or a new one."""
    if not track_ids:
        return
    await _lock(s)
    job = await s.scalar(select(Job).where(Job.kind == JOB, Job.status == "queued").order_by(Job.id).limit(1))
    if job is not None:
        have = list(job.payload_json.get("track_ids") or [])
        more = sorted(set(track_ids) - set(have))
        if more:
            job.payload_json = {"track_ids": [*have, *more]}
        return
    await enqueue(s, JOB, {"track_ids": sorted(track_ids)}, priority=PRIORITY, max_attempts=1)
    notify_after_commit(s)


async def waiting(s: AsyncSession) -> dict[int, bool]:
    """The texts that wait to be read: track → whether it is being read now."""
    out: dict[int, bool] = {}
    for status, payload in await s.execute(select(Job.status, Job.payload_json).where(
            Job.kind == JOB, Job.status.in_(("queued", "running")))):
        for track_id in payload.get("track_ids") or []:
            out[track_id] = out.get(track_id, False) or status == "running"
    return out
