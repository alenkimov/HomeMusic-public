"""The same recording checks for a nightly pass and a changed track."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.events import bus
from app.jobs.queue import enqueue, handler, notify_after_commit
from app.models import Job, Track
from app.tidy import ai, autopilot, kinds, progress, scan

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

    await run(track_id=track_id)
    bus.broadcast("tidy", {"kind": "checked"})


@dataclass
class Result:
    found: int = 0
    done: int = 0
    dropped: int = 0
    ai_state: str = "off"


async def run(*, track_id: int | None = None, run_id: int | None = None) -> Result:
    result = Result()
    scope = {track_id} if track_id is not None else None
    affected = set(scope) if scope is not None else None

    async def apply(area: str, ids: set[int] | None = scope) -> None:
        result.done += await autopilot.apply(run_id, areas={area}, track_ids=ids)

    async with session_scope() as s:
        trust = await autopilot.trust(s)
        if affected is not None:
            affected.update(await kinds.lyrics_waiting(s, scope))
            result.dropped += await kinds.drop_stale(s, track_ids=scope)
        budget = await ai.Budget.of_month(s) if ai.available() else None
    on = {area for area, level in trust.levels.items() if level != "off"}

    async def step(key: str) -> None:  # the whole library's look-through: how far it has got
        if scope is None:
            await progress.step(key)

    await step("titles")
    if "titles" in on:
        async with session_scope() as s:
            result.found += await scan._titles(s, track_id)
        await apply("titles")
    await step("artists")
    if scope is None and on & {"artists", "doubles"}:
        from app.library import acoustic

        await acoustic.compare_new(None)
    if scope is None and "artists" in on:
        async with session_scope() as s:
            result.found += await scan._profiles(s)
        async with session_scope() as s:
            result.found += await scan._twins(s, budget)
        async with session_scope() as s:
            result.found += await scan._artists(s, budget)
        await apply("artists")
    await step("cyrillic")
    if "cyrillic" in on:  # what a catalog writes in Cyrillic needs no AI
        async with session_scope() as s:
            result.found += await scan._cyrillic(s, budget, track_id)
        await apply("cyrillic")

    await step("doubles")
    if on & {"doubles", "versions"}:
        async with session_scope() as s:
            result.dropped += await kinds.drop_stale(s, section="versions", track_ids=scope)
    if "doubles" in on:
        async with session_scope() as s:
            result.found += await scan._doubles(s, track_id, related_ids=affected)
        await apply("doubles")
    await step("versions")
    if "versions" in on:
        focus = [track_id]
        if track_id is not None and result.done:
            async with session_scope() as s:
                if await s.get(Track, track_id) is None:
                    focus = list(await s.scalars(select(Track.id).where(Track.id.in_(affected)).order_by(Track.id)))
        async with session_scope() as s:
            for ident in focus:
                result.found += await scan._versions(s, budget, ident)
        async with session_scope() as s:
            for ident in focus:
                result.found += await scan._version_tails(s, budget, ident)
            if affected is not None:
                affected.update(await kinds.lyrics_waiting(s, set(focus)))
        await apply("versions", set(focus) if scope is not None else None)

    await step("lyrics")
    if "lyrics" in on:
        async with session_scope() as s:
            result.dropped += await kinds.drop_stale(s, section="lyrics", track_ids=affected)
        async with session_scope() as s:
            result.found += await scan._lyrics(s, budget, affected)
        async with session_scope() as s:
            result.found += await scan._uncensor(s, budget, affected)
        await apply("lyrics", affected)
    result.ai_state = "off" if budget is None else "ok" if budget.left else "limit"
    return result
