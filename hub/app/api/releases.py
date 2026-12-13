"""«Релизы» (app/releases.py): the feed of what followed artists have put out."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends
from pydantic import Field, PositiveInt
from sqlalchemy.ext.asyncio import AsyncSession

from app import releases, timings
from app.api.schemas.common import OkOut
from app.auth import current_user
from app.db import get_session
from app.events import bus
from app.models.accounts import User
from app.schema import Schema

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/releases", tags=["releases"])


@router.get("")
async def feed(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> releases.ReleasesOut:
    """The feed as the Hub has it now. What an opening adds — the releases of an artist followed since the last look,
    the tracks of the newest — is looked up meanwhile (`_look`), and the page is told when it comes: the feed never
    waits for the catalogs, nor for the check of every followed artist that may be going on (`releases.loop`)."""
    if user.id not in _looking:
        _looking.add(user.id)
        task = asyncio.create_task(_look(user.id))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return await releases.feed(s, user.id)


_looking: set[int] = set()
_tasks: set[asyncio.Task] = set()


async def _look(user_id: int) -> None:
    timings.detach()  # its time is not the answer's that started it
    try:
        await releases.refresh(user_id, only_new=True)  # tells the page itself when it adds a release
        if await releases.fill_tracks(user_id, releases.FILL_AT_ONCE):
            bus.publish(user_id, "library", {"kind": "releases"})
    except Exception:
        log.exception("releases of user %s not looked up", user_id)
    finally:
        _looking.discard(user_id)


class ReleasesCountOut(Schema):
    unseen: int  # releases of followed artists not seen yet
    artists: int  # how many artists are followed


@router.get("/count")
async def count(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> ReleasesCountOut:
    with timings.phase("follows"):
        artists = await releases.followed(s, user.id)
    with timings.phase("unseen"):
        unseen = await releases.unseen(s, user.id, artists)
    return ReleasesCountOut(unseen=unseen, artists=len(artists))


class SeenIn(Schema):
    ids: list[PositiveInt] = Field(max_length=releases.FEED_LIMIT)


@router.post("/seen")
async def seen(body: SeenIn | None = None, user: User = Depends(current_user),
               s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    await releases.mark_seen(s, user.id, ids=body.ids if body else None)
    return OkOut()
