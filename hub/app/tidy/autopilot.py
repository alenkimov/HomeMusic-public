"""What «Наведение порядка» does by itself, and how far it is trusted to («Доверие»).

The proposals fall into areas (`AREAS`). An area is done by itself («auto»: a sure proposal of it — by a rule, or
by the AI sure of it — is accepted by the look-through, nobody asked), asked about («ask»: every proposal waits for
an answer), or not looked for at all («off»). Whatever was done by itself is in the journal, marked so, with the
look-through that did it (`TidyRun`): taken back one by one, or the whole look-through at once.

The fuse: what tells a rule (or the AI) gone wrong is people taking back what it did, not how much there is to do —
a library put in order the first time has hundreds of the same thing to put right. A kind of proposal of one author
(the rules of titles, the AI of lyrics…) stops being done by itself when people took back `FUSE_MIN` or more and
`fuse` per cent or more of what it did by itself in the last `FUSE_DAYS` days: its sure proposals wait for a person
then, and the look-through says so (`TidyRun.fused`). It is done by itself again when what was taken back gets old.

A proposal taken back is not done again: its question was answered (`kinds.offer` does not ask it twice).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.models import AppSetting, TidyProposal, User, utcnow
from app.tidy import kinds

log = logging.getLogger(__name__)

Level = Literal["auto", "ask", "off"]
LEVELS: tuple[Level, ...] = ("auto", "ask", "off")
KEY = "tidy_trust"
FUSE = 10  # per cent of what a kind did by itself that people took back
FUSE_MIN = 3  # taken back at the least, for the fuse to look
FUSE_DAYS = 30
ALBUM_ATTACHMENTS = "album_attachments"

# area -> its title on the page and its kinds, in the order the look-through does them by itself: the artists before
# the doubles (a twin case joins the recordings of both itself)
AREAS: dict[str, tuple[str, tuple[str, ...]]] = {
    "titles": ("Лишнее в названиях", ("title",)),
    "cyrillic": ("Кириллица в названиях", ("cyrillic",)),
    "artists": ("Исполнители и двойники", ("twin", "artist", "profile")),
    "doubles": ("Одна запись дважды", ("double",)),
    "versions": ("Версии песен", ("version", "vtail")),
    "lyrics": ("Тексты песен", ("lyrics", "uncensor")),
    ALBUM_ATTACHMENTS: ("Синглы и EP в альбомах", ("album_edition",)),
}
AREA_OF = {kind: area for area, (_, ks) in AREAS.items() for kind in ks}


@dataclass
class Trust:
    levels: dict[str, Level] = field(default_factory=lambda: dict.fromkeys(AREAS, "auto"))
    fuse: int = FUSE

    def of(self, kind: str) -> Level:
        area = AREA_OF.get(kind)
        return self.levels.get(area, "ask") if area else "ask"  # a kind of no area (a listener's own) is asked


async def trust(s: AsyncSession) -> Trust:
    row = await s.get(AppSetting, KEY)
    said = dict(row.value_json) if row is not None else {}
    levels = {area: lvl if (lvl := (said.get("levels") or {}).get(area)) in LEVELS else "auto" for area in AREAS}
    fuse = said.get("fuse")
    return Trust(levels=levels, fuse=fuse if isinstance(fuse, int) and 1 <= fuse <= 100 else FUSE)


async def taken_back(s: AsyncSession, fuse: int) -> dict[tuple[str, str], tuple[int, int]]:
    """(kind, author) -> (taken back, done by itself) of the last `FUSE_DAYS` days, of those the fuse stops: people
    took back `FUSE_MIN` or more and `fuse` per cent or more of what they did."""
    since = utcnow() - timedelta(days=FUSE_DAYS)
    rows = (await s.execute(
        select(TidyProposal.kind, TidyProposal.by,
               func.count().filter(TidyProposal.state == "reverted"), func.count())
        .where(TidyProposal.auto, TidyProposal.state.in_(("accepted", "reverted")),
               func.coalesce(TidyProposal.decided_at, TidyProposal.created_at) >= since)
        .group_by(TidyProposal.kind, TidyProposal.by))).all()
    return {(kind, by): (back, done) for kind, by, back, done in rows
            if back >= FUSE_MIN and back * 100 >= fuse * done}


async def set_trust(s: AsyncSession, value: Trust) -> None:
    if set(value.levels) - set(AREAS) or any(v not in LEVELS for v in value.levels.values()) or not 1 <= value.fuse <= 100:
        raise ValueError("Такого уровня доверия нет")
    data = {"levels": {area: value.levels.get(area, "auto") for area in AREAS}, "fuse": value.fuse}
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
                artist_id: int | None = None) -> tuple[int, dict[str, dict[str, Any]]]:
    """Accept the sure proposals of the areas trusted to be done by themselves, each in a transaction of its own (a
    join of two artists holds the library while it is done, not the whole look-through). Returns how many were done
    and where the fuse stopped it («kind:author» → the kind, the author, how much was taken back of how much done,
    how many wait for a person)."""
    async with session_scope() as s:
        level = await trust(s)
        actor = await _actor(s)
        stopped = await taken_back(s, level.fuse)
        pending = await kinds.lyrics_waiting(s, comparison_only=True) if "versions" in areas else set()
    if actor is None:
        return 0, {}
    done, fused = 0, {}
    for area, (_, area_kinds) in AREAS.items():
        if area not in areas or level.levels[area] != "auto" or (artist_id is not None and area != ALBUM_ATTACHMENTS):
            continue
        for kind in area_kinds:
            async with session_scope() as s:
                query = select(TidyProposal.id, TidyProposal.by).where(
                    TidyProposal.kind == kind, TidyProposal.state == "open", TidyProposal.sure,
                    TidyProposal.user_id.is_(None))
                if track_ids is not None:
                    query = query.where(TidyProposal.subject_type == "track", or_(
                        TidyProposal.subject_id.in_(track_ids), kinds.recording_peer().in_(track_ids),
                    ))
                if artist_id is not None:
                    query = query.where(TidyProposal.was_json["artist_id"].as_integer() == artist_id)
                if area == "versions" and pending:
                    query = query.where(TidyProposal.subject_id.not_in(pending))
                    if kind == "version":
                        query = query.where(kinds.recording_peer().not_in(pending))
                rows = (await s.execute(query.order_by(TidyProposal.id))).all()
            for by in sorted({b for _, b in rows}):
                ids = [i for i, b in rows if b == by]
                if (kind, by) in stopped:  # people took back too much of it: a person decides now
                    back, of = stopped[(kind, by)]
                    fused[f"{kind}:{by}"] = {"kind": kind, "by": by, "taken_back": back, "done": of, "waiting": len(ids)}
                    continue
                for proposal_id in ids:
                    done += await _accept(proposal_id, actor, run_id)
    return done, fused


async def _accept(proposal_id: int, actor_id: int, run_id: int | None) -> int:
    async with session_scope() as s:
        p, actor = await s.get(TidyProposal, proposal_id), await s.get(User, actor_id)
        if p is None or p.state != "open" or not p.sure or actor is None or not actor.is_admin:
            return 0
        kind = p.kind
        if kind == "album_edition" and (await trust(s)).of(kind) != "auto":
            return 0
        try:
            async with s.begin_nested():
                after = await kinds.accept(s, actor, p, automatic=True)
        except kinds.NeedsReview as e:
            await s.execute(update(TidyProposal).where(TidyProposal.id == proposal_id, TidyProposal.state == "open")
                            .values(sure=False))
            log.info("tidy: %s %s needs review: %s", kind, proposal_id, e)
            return 0
        except kinds.Changed:
            return 0  # changed since it was found: the proposal is gone (`accept` dropped it)
        except (PermissionError, ValueError) as e:
            log.info("tidy: %s %s not done by itself: %s", kind, proposal_id, e)
            return 0
        p.auto, p.run_id, p.decided_by = True, run_id, None
        await after.queue(s, None)
    return 1


async def revert_run(s: AsyncSession, user: User, run_id: int) -> tuple[int, int, kinds.After]:
    """Take back what a look-through did by itself, the latest first; what cannot be (changed since) is left.
    Returns how many were taken back, how many not, and what has to follow."""
    rows = list((await s.execute(select(TidyProposal).where(
        TidyProposal.run_id == run_id, TidyProposal.auto, TidyProposal.state == "accepted")
        .order_by(TidyProposal.decided_at.desc(), TidyProposal.id.desc()))).scalars())
    after = kinds.After(rewrite=set(), playlists=set())
    back = failed = 0
    for p in rows:
        try:
            async with s.begin_nested():
                done = await kinds.revert(s, user, p)
        except (kinds.Changed, PermissionError, ValueError):
            failed += 1
            continue
        back += 1
        after.rewrite |= done.rewrite
        after.scan = after.scan or done.scan
        after.playlists |= done.playlists or set()
    return back, failed, after
