"""Proposals that wait for Spotify's recording codes (ISRC): a job asks for them (`app.tidy.spotify_isrc`),
queued while any wait."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.queue import enqueue, notify_after_commit
from app.models.system import Job
from app.models.tidy import TidyProposal
from app.tidy import kinds

JOB = "tidy_spotify_isrc"


QUEUE_DELAY_S = 60


def pending_codes():
    return select(TidyProposal).where(TidyProposal.state == "open", kinds.waiting_for_codes())


async def request(s: AsyncSession) -> None:
    await s.execute(select(func.pg_advisory_xact_lock(7013445)))
    if await s.scalar(select(Job.id).where(Job.kind == JOB, Job.status == "queued").limit(1)) is not None:
        return
    if await s.scalar(pending_codes().with_only_columns(TidyProposal.id).limit(1)) is not None:
        await enqueue(s, JOB, delay_s=QUEUE_DELAY_S, priority=-8, max_attempts=1)
        notify_after_commit(s)
