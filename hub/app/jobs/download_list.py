"""«Загрузки» as a user sees them: their groups (their own, a transfer's, a mix's, the wave's, a better file's)
and sections, a page of them, the ones asked again or hidden."""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import and_, func, not_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.imports.core import reconcile_filed
from app.imports.import_state import display_title
from app.jobs.schemas import (
    DownloadGroupOut,
    DownloadsOverviewOut,
)
from app.library.owned import ACTIVE_STATUSES, ORIGINS
from app.library.tracks import has_file
from app.models.accounts import User
from app.models.base import utcnow
from app.models.downloads import DownloadItem
from app.models.imports import Import, ImportCollection

TAB_STATUSES = {"now": ACTIVE_STATUSES, "review": ("failed", "needs_review"), "done": ("done", "cancelled")}
# the Hub's own groups that are only shown while under way: a mix that missed a track or the wave's done ones are
# nobody's business
UNDER_WAY_ONLY = ("mix", "wave", "upgrade")


def group_where(group: str):
    """The downloads of a group of «Загрузки» (`DownloadGroupOut.key`): the order of `owned.origin`."""
    qj = DownloadItem.query_json
    asked = func.coalesce(qj["requested"].as_boolean(), False)
    if group == "own":
        return or_(asked, and_(DownloadItem.import_id.is_(None), *(not_(qj.has_key(k)) for k in ORIGINS)))
    if group.startswith("import:") and group[7:].isdigit():
        return and_(not_(asked), DownloadItem.import_id == int(group[7:]))
    if group in UNDER_WAY_ONLY:
        before = ORIGINS[1:ORIGINS.index(group)]
        return and_(not_(asked), DownloadItem.import_id.is_(None), qj.has_key(group), *(not_(qj.has_key(k)) for k in before))
    raise HTTPException(400, "Нет такой группы загрузок")


async def items(s: AsyncSession, user: User, *, status: str | None, limit: int, quiet: bool, group: str | None,
                before: int | None) -> list[DownloadItem]:
    stmt = select(DownloadItem).where(DownloadItem.user_id == user.id, DownloadItem.hidden.is_(False))
    if not quiet:
        stmt = stmt.where(group_where("own"))
    if group:
        stmt = stmt.where(group_where(group))
    if before is not None:
        stmt = stmt.where(DownloadItem.id < before)
    if status:
        stmt = stmt.where(DownloadItem.status.in_([x.strip() for x in status.split(",") if x.strip()]))
    return list((await s.execute(stmt.order_by(DownloadItem.id.desc()).limit(limit))).scalars())


async def overview(s: AsyncSession, user: User) -> DownloadsOverviewOut:
    qj = DownloadItem.query_json
    keys = (DownloadItem.status, DownloadItem.import_id, func.coalesce(qj["requested"].as_boolean(), False),
            *(qj.has_key(k) for k in ORIGINS[1:]))
    rows = (await s.execute(select(*keys, func.count()).where(
        DownloadItem.user_id == user.id, DownloadItem.hidden.is_(False)).group_by(*keys))).all()
    tab_of = {st: tab for tab, sts in TAB_STATUSES.items() for st in sts}
    groups: dict[str, DownloadGroupOut] = {}
    for status, import_id, asked, *flags, n in rows:
        tab = tab_of.get(status)
        if tab is None:
            continue
        if asked:
            key = "own"
        elif import_id is not None:
            key = f"import:{import_id}"
        else:
            key = next((k for k, on in zip(ORIGINS[1:], flags, strict=True) if on), "own")
        if key in UNDER_WAY_ONLY and tab != "now":
            continue
        g = groups.setdefault(key, DownloadGroupOut(key=key, origin=None if key == "own" else key.split(":")[0],
                                                    import_id=import_id if key.startswith("import:") else None))
        setattr(g, tab, getattr(g, tab) + n)
    ids = [g.import_id for g in groups.values() if g.import_id is not None]
    if ids:
        colls: dict[int, list[ImportCollection]] = {}
        for c in (await s.execute(select(ImportCollection).where(ImportCollection.import_id.in_(ids)))).scalars():
            colls.setdefault(c.import_id, []).append(c)

        for imp in (await s.execute(select(Import).where(Import.id.in_(ids)))).scalars():
            g = groups[f"import:{imp.id}"]
            g.source, g.title, g.import_status = imp.source, display_title(imp, colls.get(imp.id, [])), imp.status
    order = {"mix": 1, "wave": 2, "upgrade": 3, "own": 4}
    out = sorted(groups.values(), key=lambda g: (order.get(g.key, 0), -(g.import_id or 0)))
    return DownloadsOverviewOut(now=sum(g.now for g in out), review=sum(g.review for g in out),
                                done=sum(g.done for g in out), groups=out)


RETRIABLE = ("failed", "needs_review", "cancelled")


async def owned_already(s: AsyncSession, item: DownloadItem) -> bool:
    """A download asked again whose track got its file meanwhile (by hand, by another download): it is done, as its
    job would find — not queued to be looked for once more. Its playlists and transfer are told."""

    track_id = (item.query_json or {}).get("meta", {}).get("track_id") or item.track_id
    if item.force or not track_id or not await has_file(s, track_id):
        return False
    item.status, item.error, item.progress, item.track_id = "done", None, 1, track_id
    item.warnings = ["Уже есть в библиотеке"]
    item.log_json = [*(item.log_json or []), {"t": utcnow().isoformat(), "kind": "ok", "text": "Уже есть в библиотеке — скачивать не нужно"}]
    await reconcile_filed(s, track_id=track_id)
    return True


async def own_items(s: AsyncSession, user: User, ids: list[int]) -> list[DownloadItem]:
    out: list[DownloadItem] = []
    ids = list(dict.fromkeys(ids))
    for i in range(0, len(ids), 400):
        out += list((await s.execute(select(DownloadItem).where(
            DownloadItem.user_id == user.id, DownloadItem.hidden.is_(False), DownloadItem.id.in_(ids[i:i + 400])))).scalars())
    return out


async def claim(s: AsyncSession, item: DownloadItem, status: str, *, chosen: dict | None, query: dict) -> bool:
    """The download queued again with its file picked, unless it changed since it was `status` (another request
    took it meanwhile)."""
    done = await s.execute(update(DownloadItem).where(DownloadItem.id == item.id, DownloadItem.status == status)
                           .values(status="queued", error=None, error_kind=None, progress=0, chosen_candidate_json=chosen,
                                   query_json=query))
    return bool(done.rowcount)


async def retriable(s: AsyncSession, user: User, group: str) -> list[int]:
    """The downloads of a group that failed or wait for a file."""
    return list((await s.execute(select(DownloadItem.id).where(
        DownloadItem.user_id == user.id, DownloadItem.hidden.is_(False), DownloadItem.status.in_(RETRIABLE[:2]),
        group_where(group)))).scalars())


async def clear(s: AsyncSession, user: User) -> int:
    """The finished and the cancelled ones hidden; how many."""
    res = await s.execute(update(DownloadItem).where(
        DownloadItem.user_id == user.id, DownloadItem.hidden.is_(False),
        DownloadItem.status.in_(("done", "cancelled"))).values(hidden=True))
    return res.rowcount or 0
