"""What «Наведение порядка» does by itself, and how far it is trusted to («Доверие»).

The proposals fall into areas (`AREAS`). An area is done by itself («auto»: a sure proposal of it — by a rule, or
by the AI sure of it — is accepted by the look-through, nobody asked), asked about («ask»: every proposal waits for
an answer), or not looked for at all («off»). Whatever was done by itself is in the journal, marked so, with the
look-through that did it (`TidyRun`): taken back one by one, or the whole look-through at once.

The fuse: a look-through does at most `fuse` proposals of one kind by itself. More than that at once looks like a
rule gone wrong rather than a library that has as much to put right: the first `fuse` are done, the rest wait for a
person, and the look-through says where it stopped (`TidyRun.fused`).

A proposal taken back is not done again: its question was answered (`kinds.offer` does not ask it twice).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.models import AppSetting, TidyProposal, User
from app.tidy import kinds

log = logging.getLogger(__name__)

Level = Literal["auto", "ask", "off"]
LEVELS: tuple[Level, ...] = ("auto", "ask", "off")
KEY = "tidy_trust"
FUSE = 50

# area -> its title on the page and its kinds, in the order the look-through does them by itself: the artists before
# the doubles (a twin case joins the recordings of both itself)
AREAS: dict[str, tuple[str, tuple[str, ...]]] = {
    "titles": ("Лишнее в названиях", ("title",)),
    "cyrillic": ("Кириллица в названиях", ("cyrillic",)),
    "artists": ("Исполнители и двойники", ("twin", "artist")),
    "doubles": ("Одна запись дважды", ("double",)),
    "versions": ("Версии песен", ("version",)),
    "lyrics": ("Тексты песен", ("lyrics", "uncensor")),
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
    return Trust(levels=levels, fuse=fuse if isinstance(fuse, int) and fuse > 0 else FUSE)


async def set_trust(s: AsyncSession, value: Trust) -> None:
    if set(value.levels) - set(AREAS) or any(v not in LEVELS for v in value.levels.values()) or value.fuse < 1:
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


async def apply(run_id: int) -> tuple[int, dict[str, int]]:
    """Accept the sure proposals of the areas trusted to be done by themselves, each in a transaction of its own (a
    join of two artists holds the library while it is done, not the whole look-through). Returns how many were done
    and where the fuse stopped it (kind → how many there were)."""
    async with session_scope() as s:
        level = await trust(s)
        actor = await _actor(s)
    if actor is None:
        return 0, {}
    done, fused = 0, {}
    for area, (_, area_kinds) in AREAS.items():
        if level.levels[area] != "auto":
            continue
        for kind in area_kinds:
            async with session_scope() as s:
                ids = list((await s.execute(select(TidyProposal.id).where(
                    TidyProposal.kind == kind, TidyProposal.state == "open", TidyProposal.sure,
                    TidyProposal.user_id.is_(None)).order_by(TidyProposal.id))).scalars())
            if len(ids) > level.fuse:
                fused[kind] = len(ids)
                ids = ids[:level.fuse]
            for proposal_id in ids:
                done += await _accept(proposal_id, actor, run_id)
    return done, fused


async def _accept(proposal_id: int, actor_id: int, run_id: int) -> int:
    async with session_scope() as s:
        p, actor = await s.get(TidyProposal, proposal_id), await s.get(User, actor_id)
        if p is None or p.state != "open" or actor is None:
            return 0
        try:
            async with s.begin_nested():
                after = await kinds.accept(s, actor, p)
        except kinds.Changed:
            return 0  # changed since it was found: the proposal is gone (`accept` dropped it)
        except (PermissionError, ValueError) as e:
            log.info("tidy: %s %s not done by itself: %s", p.kind, p.id, e)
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
