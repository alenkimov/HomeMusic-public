"""What «Наведение порядка» does by itself, and how far it is trusted to («Доверие»).

The proposals fall into areas (`AREAS`). An area is done by itself («auto»: a sure proposal of it — by a rule, or
by the AI sure of it — is accepted by the look-through, nobody asked), asked about («ask»: every proposal waits for
an answer), or not looked for at all («off»). Whatever was done by itself is in the journal, marked so, with the
look-through that did it (`TidyRun`): taken back one by one, or the whole look-through at once.

A proposal taken back is not done again: its question was answered (`kinds.offer` does not ask it twice).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.models.accounts import User
from app.models.system import AppSetting
from app.models.tidy import TidyProposal
from app.tidy import edition_ties, kind_lyrics, kinds, outcome, progress
from app.tidy.areas import ALBUM_ATTACHMENTS, AREA_OF, AREAS

log = logging.getLogger(__name__)

Level = Literal["auto", "ask", "off"]
LEVELS: tuple[Level, ...] = ("auto", "ask", "off")
KEY = "tidy_trust"


@dataclass
class Trust:
    levels: dict[str, Level] = field(default_factory=lambda: dict.fromkeys(AREAS, "auto"))

    def of(self, kind: str) -> Level:
        area = AREA_OF.get(kind)
        return self.levels.get(area, "ask") if area else "ask"  # a kind of no area (a listener's own) is asked


async def trust(s: AsyncSession) -> Trust:
    row = await s.get(AppSetting, KEY)
    said = dict(row.value_json) if row is not None else {}
    levels = {area: lvl if (lvl := (said.get("levels") or {}).get(area)) in LEVELS else "auto" for area in AREAS}
    return Trust(levels=levels)


async def set_trust(s: AsyncSession, value: Trust) -> None:
    if set(value.levels) - set(AREAS) or any(v not in LEVELS for v in value.levels.values()):
        raise ValueError("Такого уровня доверия нет")
    data = {"levels": {area: value.levels.get(area, "auto") for area in AREAS}}
    row = await s.get(AppSetting, KEY)
    if row is None:
        s.add(AppSetting(key=KEY, value_json=data))
    else:
        row.value_json = data
    await s.flush()


async def _actor(s: AsyncSession) -> int | None:
    """Whose hands a change done by itself is done by (the edits' journal names somebody): the library's admin."""
    return (await s.execute(select(User.id).where(User.is_admin).order_by(User.id).limit(1))).scalar_one_or_none()


async def apply(run_id: int | None, *, areas: set[str], track_ids: set[int] | None = None,
                artist_id: int | None = None) -> int:
    """Accept the sure proposals of the areas trusted to be done by themselves, each in a transaction of its own (a
    join of two artists holds the library while it is done, not the whole look-through). Returns how many were done."""
    async with session_scope() as s:
        level = await trust(s)
        actor = await _actor(s)
        pending = await kind_lyrics.lyrics_waiting(s, comparison_only=True) if "versions" in areas else set()
    if actor is None:
        return 0
    done = 0
    for area, (_, area_kinds) in AREAS.items():
        if area not in areas or level.levels[area] != "auto" or (artist_id is not None and area != ALBUM_ATTACHMENTS):
            continue
        for kind in area_kinds:
            async with session_scope() as s:
                query = select(TidyProposal.id).where(
                    TidyProposal.kind == kind, TidyProposal.state == "open", TidyProposal.sure,
                    TidyProposal.user_id.is_(None))
                if track_ids is not None:
                    query = query.where(TidyProposal.subject_type == "track", or_(
                        TidyProposal.subject_id.in_(track_ids), kind_lyrics.recording_peer().in_(track_ids),
                    ))
                if artist_id is not None:
                    query = query.where(TidyProposal.was_json["artist_id"].as_integer() == artist_id)
                if area == "versions" and pending:
                    query = query.where(TidyProposal.subject_id.not_in(pending))
                    if kind == "version":
                        query = query.where(kind_lyrics.recording_peer().not_in(pending))
                ids = list((await s.execute(query.order_by(TidyProposal.id))).scalars())
            confirmed_ids: set[int] = set()
            prop_releases: dict[int, tuple[int, int]] = {}
            if kind == "album_edition" and ids:
                async with session_scope() as s:
                    rows = list(await s.scalars(select(TidyProposal).where(TidyProposal.id.in_(ids)).order_by(TidyProposal.id)))
                    checks = await edition_ties.still_confirmed_batch(s, rows)
                    unconfirmed = [pid for pid, ok in checks.items() if not ok]
                    if unconfirmed:
                        await s.execute(
                            update(TidyProposal)
                            .where(TidyProposal.id.in_(unconfirmed), TidyProposal.state == "open")
                            .values(sure=False)
                        )
                    confirmed_ids = {pid for pid, ok in checks.items() if ok}
                    order_key = {
                        row.id: (bool((row.was_json or {}).get("attachment")), row.id)
                        for row in rows
                    }
                    prop_releases = {
                        row.id: (row.subject_id, int((row.to_json or {}).get("into") or 0))
                        for row in rows
                    }
                    ids = sorted(
                        (pid for pid in ids if pid in confirmed_ids),
                        key=lambda pid: order_key.get(pid, (True, pid)),
                    )
            await progress.more(len(ids))
            mutated_releases: set[int] = set()
            for proposal_id in ids:
                rel_pair = prop_releases.get(proposal_id)
                can_skip_recheck = (
                    proposal_id in confirmed_ids
                    and (rel_pair is None or not ({rel_pair[0], rel_pair[1]} & mutated_releases))
                )
                got = await _accept(proposal_id, actor, run_id, pre_confirmed=can_skip_recheck)
                if got and rel_pair is not None:
                    mutated_releases.update(rel_pair)
                done += got
                await progress.tick(area=area if got else None)
    return done


async def _accept(proposal_id: int, actor_id: int, run_id: int | None, *, pre_confirmed: bool = False) -> int:
    async with session_scope() as s:
        p, actor = await s.get(TidyProposal, proposal_id), await s.get(User, actor_id)
        if p is None or p.state != "open" or not p.sure or actor is None or not actor.is_admin:
            return 0
        kind = p.kind
        if kind == "album_edition" and (await trust(s)).of(kind) != "auto":
            return 0
        try:
            async with s.begin_nested():
                after = await kinds.accept(s, actor, p, automatic=True, pre_confirmed=pre_confirmed)
        except outcome.NeedsReview as e:
            await s.execute(update(TidyProposal).where(TidyProposal.id == proposal_id, TidyProposal.state == "open")
                            .values(sure=False))
            log.info("tidy: %s %s needs review: %s", kind, proposal_id, e)
            return 0
        except outcome.Changed:
            return 0  # changed since it was found: the proposal is gone (`accept` dropped it)
        except (PermissionError, ValueError) as e:
            log.info("tidy: %s %s not done by itself: %s", kind, proposal_id, e)
            return 0
        except SQLAlchemyError:
            log.exception("tidy: %s %s database error during automatic accept", kind, proposal_id)
            return 0
        p.auto, p.run_id, p.decided_by = True, run_id, None
        await after.queue(s, None)
    return 1


async def revert_run(s: AsyncSession, user: User, run_id: int) -> tuple[int, int, outcome.After]:
    """Take back what a look-through did by itself, the latest first; what cannot be (changed since) is left.
    Returns how many were taken back, how many not, and what has to follow."""
    rows = list((await s.execute(select(TidyProposal).where(
        TidyProposal.run_id == run_id, TidyProposal.auto, TidyProposal.state == "accepted")
        .order_by(TidyProposal.decided_at.desc(), TidyProposal.id.desc()))).scalars())
    after = outcome.After(rewrite=set(), playlists=set())
    back = failed = 0
    for p in rows:
        try:
            async with s.begin_nested():
                done = await kinds.revert(s, user, p)
        except (outcome.Changed, PermissionError, ValueError):
            failed += 1
            continue
        back += 1
        after.rewrite |= done.rewrite
        after.scan = after.scan or done.scan
        after.playlists |= done.playlists or set()
    return back, failed, after
