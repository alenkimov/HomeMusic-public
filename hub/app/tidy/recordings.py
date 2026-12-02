"""Recheck a recording when its main file or a review decision changes."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.events import bus
from app.jobs.queue import enqueue, handler, notify_after_commit
from app.models import Job, Track, TrackFile
from app.tidy import ai, autopilot, kinds, scan

JOB = "tidy_recording"


def _queued(track_id: int):
    return select(Job).where(Job.kind == JOB, Job.status == "queued",
                             Job.payload_json["track_id"].as_integer() == track_id).order_by(Job.id).with_for_update()


async def _lock_queue(s: AsyncSession, track_id: int) -> None:
    await s.execute(select(func.pg_advisory_xact_lock(7013440, track_id)))


async def request(s: AsyncSession, track_ids: set[int]) -> None:
    for track_id in sorted(track_ids):
        await _lock_queue(s, track_id)
        if await s.scalar(_queued(track_id).limit(1)) is None:
            await enqueue(s, JOB, {"track_id": track_id}, priority=-4, delay_s=2)
            notify_after_commit(s)


@handler(JOB)
async def check_recording(job: Job) -> None:
    track_id = job.payload_json["track_id"]
    async with session_scope() as s:
        await _lock_queue(s, track_id)
        for pending in await s.scalars(_queued(track_id).where(Job.id != job.id)):
            pending.status = "done"

    affected = {track_id}
    async with session_scope() as s:
        trust = await autopilot.trust(s)
        affected.update(await kinds.lyrics_waiting(s, {track_id}))
        await kinds.drop_stale(s, track_ids={track_id})
    if trust.levels.get("doubles") != "off":
        async with session_scope() as s:
            await scan._doubles(s, track_id, related_ids=affected)

    async with session_scope() as s:
        budget = await ai.Budget.of_month(s) if ai.available() else None
        if trust.levels.get("versions") != "off" and track_id not in await kinds.lyrics_waiting(s, {track_id}):
            await scan._versions(s, budget, track_id)
            await scan._version_tails(s, budget, track_id)

    if trust.levels.get("lyrics") != "off":
        async with session_scope() as s:
            affected.update(await kinds.lyrics_waiting(s, {track_id}))
            await kinds.drop_stale(s, section="lyrics", track_ids=affected)
            main_id = TrackFile.track_id.in_(affected)
            ready = set(await s.scalars(select(TrackFile.track_id).where(
                main_id, TrackFile.main, func.octet_length(TrackFile.chroma) > 0,
            )))
            without_file = select(Track.id).where(Track.id.in_(affected), ~select(TrackFile.id).where(
                TrackFile.track_id == Track.id, TrackFile.main,
            ).exists())
            ready.update(await s.scalars(without_file))
            await scan._lyrics(s, budget, ready)
            await scan._uncensor(s, budget, ready)
    bus.broadcast("tidy", {"kind": "checked"})
