"""What follows an answer to «Наведение порядка»: the recordings to compare again, the jobs and the events after it;
the sure proposals of a tab accepted at once."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.events import bus
from app.jobs.queue import notify
from app.models.accounts import User
from app.models.tidy import TidyProposal
from app.tidy import (
    kind_common,
    kind_lyrics,
    kinds,
    outcome,
)
from app.tidy.recheck import request
from app.tidy.schemas import (
    AcceptSureOut,
    Tab,
)
from app.tidy.shown import mine


def recordings_changed(p: TidyProposal) -> set[int]:
    if p.subject_type != "track" or p.kind not in (*kind_lyrics.RECORDING_KINDS, "title", "cyrillic"):
        return set()
    return {i for i in (p.subject_id, p.to_json.get("of"), p.to_json.get("keep")) if i is not None}


async def done(s: AsyncSession, user: User, after: outcome.After | None) -> None:
    if after is not None:
        await after.queue(s, user)
    await s.commit()
    notify()
    if after is not None:
        bus.publish(user.id, "library", {"kind": "changed", "album_id": None})
    bus.broadcast("tidy", {"kind": "decided"})


async def accept_sure(s: AsyncSession, user: User, tab: Tab, fix: str | None) -> AcceptSureOut:
    query = select(TidyProposal.id).where(kind_common.tab_column() == tab, kinds.visible_open(), TidyProposal.sure, mine(user))
    if fix:
        query = query.where(kind_common.fix_column() == fix)
    ids = list((await s.execute(query.order_by(TidyProposal.id))).scalars())
    accepted = failed = 0
    after = outcome.After(rewrite=set(), playlists=set())
    track_ids: set[int] = set()
    for proposal_id in ids:
        p = await s.get(TidyProposal, proposal_id)
        try:
            async with s.begin_nested():
                did = await kinds.accept(s, user, p, automatic=p.kind == "album_edition")
        except (outcome.Changed, PermissionError, ValueError):
            failed += 1
            continue
        accepted += 1
        track_ids.update(recordings_changed(p))
        after.rewrite |= did.rewrite
        after.scan = after.scan or did.scan
        after.playlists |= did.playlists or set()
    await request(s, track_ids)
    await done(s, user, after)
    return AcceptSureOut(accepted=accepted, failed=failed)
