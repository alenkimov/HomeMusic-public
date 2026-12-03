"""The texts the look-through doubts, laid against the other sources of the song — in the background, one by one.

A text with a line that only looks like an advert, or with words hidden by censorship, is decided by what the other
sources of the song have (`scan._lyrics`, `scan._uncensor`): every enabled source is asked for it once, until the
text changes. A text found now is asked at once (its track's check, `app.tidy.recordings`); the library's old texts
the nightly look-through finds are not asked inside it — a look-through would stand while hundreds of texts are
read — but queued here: read a few at a time with a pause between them, each text's proposals made and done (where
trusted to be) as soon as its sources answer. Only the doubted texts are read, never the whole library: a text
nothing is doubted of needs no other source. Until then the text waits for data («Ждём данных»).
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.events import bus
from app.jobs.queue import enqueue, handler, notify_after_commit
from app.models import Job

JOB = "tidy_lyric_sources"
BATCH = 20  # texts a job reads before it queues the rest: it does not hold a worker for hours
PAUSE_S = 2.0  # between texts: every source is asked for each, and they are free services
PRIORITY = -20  # with the lyrics' own scan: the last of the background work
log = logging.getLogger(__name__)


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


@handler(JOB)
async def read(job: Job) -> None:
    from app.tidy import ai, autopilot, kinds, scan

    ids = list(job.payload_json.get("track_ids") or [])
    now, rest = ids[:BATCH], ids[BATCH:]
    if rest:  # the rest waits in the queue, where the next look-through adds to it
        async with session_scope() as s:
            await request(s, set(rest))
    async with session_scope() as s:
        if (await autopilot.trust(s)).levels["lyrics"] == "off":
            return
    for track_id in now:
        try:
            async with session_scope() as s:
                budget = await ai.Budget.of_month(s) if ai.available() else None
                await kinds.drop_stale(s, section="lyrics", track_ids={track_id})
                await scan._lyrics(s, budget, {track_id})
                await scan._uncensor(s, budget, {track_id})
            await autopilot.apply(None, areas={"lyrics"}, track_ids={track_id})
        except Exception as e:  # a source away: the next look-through queues it again
            log.info("tidy: the lyrics sources of %s not read: %r", track_id, e)
        await asyncio.sleep(PAUSE_S)
    bus.broadcast("tidy", {"kind": "checked"})
