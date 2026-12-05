"""A changed track asks for its recordings to be checked again: one job of the queue a track, however many
changes asked for it (`app.tidy.recordings` checks)."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.queue import enqueue, notify_after_commit
from app.models.system import Job

JOB = "tidy_recording"


def queued_check(track_id: int):
    return select(Job).where(Job.kind == JOB, Job.status == "queued",
                             Job.payload_json["track_id"].as_integer() == track_id).order_by(Job.id).with_for_update()


async def lock_check_queue(s: AsyncSession, track_id: int) -> None:
    await s.execute(select(func.pg_advisory_xact_lock(7013440, track_id)))


async def request(s: AsyncSession, track_ids: set[int]) -> None:
    for track_id in sorted(track_ids):
        await lock_check_queue(s, track_id)
        if await s.scalar(queued_check(track_id).limit(1)) is None:
            await enqueue(s, JOB, {"track_id": track_id}, priority=-4, delay_s=2)
            notify_after_commit(s)
