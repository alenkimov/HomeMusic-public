"""Who uses the Hub, as the admin sees them: the Hub's users and Navidrome's, what each spent on the AI, downloaded,
added and uploaded, and the invite they came by."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import avatars
from app.auth import user_navidrome
from app.errors import EXTERNAL_ERRORS
from app.library.navidrome import NavidromeAdmin
from app.models.accounts import AiUsage, Invite, User
from app.models.base import utcnow
from app.models.downloads import DownloadItem, Upload
from app.models.library import Track, TrackFile
from app.models.plays import PlayEvent
from app.permissions import effective_permissions, effective_role

log = logging.getLogger(__name__)

ACTIVE = ("queued", "searching", "downloading", "tagging", "importing")
ND_TIMEOUT_S = 8


def nd_time(value: Any) -> datetime | None:
    """Navidrome's RFC 3339 time ("2026-10-19T22:39:45.908050132Z") as naive UTC, like the Hub's own."""
    if not value:
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        head, _, tail = text.partition(".")
        if tail:  # Python takes at most 6 fraction digits
            digits = "".join(ch for ch in tail if ch.isdigit())
            text = f"{head}.{digits[:6]}{tail[len(digits):]}"
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.replace(tzinfo=None) - (dt.utcoffset() or timedelta(0))


async def nd_users() -> list[dict]:
    try:
        async with NavidromeAdmin() as nd:
            return await asyncio.wait_for(nd.list_users(), timeout=ND_TIMEOUT_S)
    except EXTERNAL_ERRORS as e:
        log.warning("navidrome user list failed: %s", e)
        return []


async def nd_counts(user: User) -> tuple[int | None, int | None]:
    """(♥ songs, playlists) of the user, from Navidrome as that user."""
    nd = user_navidrome(user)
    try:
        starred, playlists = await asyncio.wait_for(asyncio.gather(nd.get_starred2(), nd.get_playlists()),
                                                    timeout=ND_TIMEOUT_S)
        return len(starred.get("song") or []), len(playlists)
    except EXTERNAL_ERRORS as e:
        log.warning("navidrome counts for %s failed: %s", user.nd_username, e)
        return None, None
    finally:
        await nd.aclose()


async def numbers(s: AsyncSession, user_ids: list[int]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = defaultdict(dict)
    if not user_ids:
        return out
    month_ago = utcnow() - timedelta(days=30)
    rows = await s.execute(
        select(AiUsage.user_id, func.sum(AiUsage.cost_usd),
               func.sum(case((AiUsage.created_at >= month_ago, AiUsage.cost_usd), else_=0)),
               func.count(AiUsage.id), func.max(AiUsage.created_at))
        .where(AiUsage.user_id.in_(user_ids)).group_by(AiUsage.user_id))
    for uid, total, last30, n, last in rows:
        out[uid].update(ai_cost_usd=round(total or 0, 6), ai_cost_30d_usd=round(last30 or 0, 6),
                        ai_requests=n, ai_last_at=last)
    rows = await s.execute(select(DownloadItem.user_id, DownloadItem.status, func.count(DownloadItem.id))
                           .where(DownloadItem.user_id.in_(user_ids))
                           .group_by(DownloadItem.user_id, DownloadItem.status))
    for uid, status, n in rows:
        key = ("downloads_done" if status == "done" else "downloads_failed" if status in ("failed", "needs_review")
               else "downloads_active" if status in ACTIVE else None)
        if key:
            out[uid][key] = out[uid].get(key, 0) + n
    rows = await s.execute(select(TrackFile.added_by, func.count(TrackFile.id))
                           .where(TrackFile.added_by.in_(user_ids)).group_by(TrackFile.added_by))
    for uid, n in rows:
        out[uid]["tracks_added"] = n
    rows = await s.execute(select(Upload.user_id, func.count(Upload.id))
                           .where(Upload.user_id.in_(user_ids), Upload.status == "imported").group_by(Upload.user_id))
    for uid, n in rows:
        out[uid]["uploads"] = n
    rows = await s.execute(select(Invite.used_by, Invite.note).where(Invite.used_by.in_(user_ids)))
    for uid, note in rows:
        out[uid]["invite_note"] = note or None
    rows = await s.execute(
        select(PlayEvent.user_id, func.max(PlayEvent.ts))
        .where(
            PlayEvent.user_id.in_(user_ids),
            PlayEvent.superseded_scrobble.is_(False),
            PlayEvent.kind.in_(("start", "skip", "finish")),
        )
        .group_by(PlayEvent.user_id)
    )
    for uid, last_play in rows:
        out[uid]["player_seen_at"] = last_play
    tg_keys = await avatars.load_tg_photo_keys(s, user_ids)
    for uid, key in tg_keys.items():
        out[uid]["_tg_photo_key"] = key
    return out


def user_row(user: User, stats: dict[str, Any], nd: dict | None, counts: tuple[int | None, int | None]) -> dict:
    role = effective_role(user)
    tg_key = stats.get("_tg_photo_key")
    return dict(
        id=user.id, username=user.nd_username, name=(nd or {}).get("name") or "", is_admin=role == "admin",
        role=role, permissions=effective_permissions(user),
        avatar_url=avatars.avatar_url(user, tg_key if isinstance(tg_key, str) else None),
        in_hub=True, created_at=user.created_at, last_seen_at=user.last_seen_at,
        player_seen_at=stats.get("player_seen_at"), email=user.email,
        starred_songs=counts[0], playlists=counts[1],
        **{k: v for k, v in stats.items() if k not in ("player_seen_at", "_tg_photo_key")},
    )


async def users(s: AsyncSession) -> list[User]:
    return list((await s.execute(select(User).order_by(User.id))).scalars())


async def ai_spent(s: AsyncSession) -> tuple[float, float]:
    """What the AI cost all of them: in all, and in the last 30 days."""
    month_ago = utcnow() - timedelta(days=30)
    total, last30 = (await s.execute(
        select(func.sum(AiUsage.cost_usd), func.sum(case((AiUsage.created_at >= month_ago, AiUsage.cost_usd), else_=0)))
    )).one()
    return round(total or 0, 6), round(last30 or 0, 6)


async def library_tracks(s: AsyncSession) -> int:
    return (await s.execute(select(func.count(Track.id)))).scalar_one()


async def ai_months(s: AsyncSession, user: User) -> list[tuple[str, float, int]]:
    """The user's AI by month, the latest 12: (YYYY-MM, cost, requests)."""
    month = func.to_char(AiUsage.created_at, "YYYY-MM")
    return [(m, round(c or 0, 6), n) for m, c, n in await s.execute(
        select(month, func.sum(AiUsage.cost_usd), func.count(AiUsage.id))
        .where(AiUsage.user_id == user.id).group_by(month).order_by(month.desc()).limit(12))]


async def ai_recent(s: AsyncSession, user: User) -> list[AiUsage]:
    return list((await s.execute(select(AiUsage).where(AiUsage.user_id == user.id)
                                 .order_by(AiUsage.id.desc()).limit(20))).scalars())


async def recent_downloads(s: AsyncSession, user: User) -> list[DownloadItem]:
    return list((await s.execute(select(DownloadItem).where(DownloadItem.user_id == user.id)
                                 .order_by(DownloadItem.id.desc()).limit(15))).scalars())
