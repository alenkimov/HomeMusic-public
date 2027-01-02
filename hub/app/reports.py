"""Database queries for listener track reports and sandboxed personal upload moderation."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import utcnow
from app.models.library import Track
from app.models.tidy import TidyAsked, TrackReport


async def find_open_desync_report(s: AsyncSession, track_id: int, user_id: int) -> TrackReport | None:
    return await s.scalar(
        select(TrackReport).where(
            TrackReport.track_id == track_id,
            TrackReport.user_id == user_id,
            TrackReport.reason == "lyrics_desync",
            TrackReport.status == "open",
        ).order_by(TrackReport.id.desc()).limit(1)
    )


async def resolve_open_desync_reports(
    s: AsyncSession,
    track_id: int,
    *,
    note: str | None = None,
    at: datetime | None = None,
) -> int:
    ids = list((await s.scalars(
        update(TrackReport)
        .where(
            TrackReport.track_id == track_id,
            TrackReport.reason == "lyrics_desync",
            TrackReport.status == "open",
        )
        .values(
            status="resolved",
            resolved_at=at or utcnow(),
            resolution_note=(note or "").strip() or None,
        )
        .returning(TrackReport.id)
    )).all())
    return len(ids)


async def has_open_report(s: AsyncSession, track_id: int, user_id: int) -> bool:
    existing = await s.scalar(
        select(TrackReport.id).where(
            TrackReport.track_id == track_id,
            TrackReport.user_id == user_id,
            TrackReport.status == "open",
        ).limit(1)
    )
    return existing is not None


async def count_recent_reports(s: AsyncSession, user_id: int, since: datetime) -> int:
    return int((await s.scalar(
        select(func.count(TrackReport.id)).where(
            TrackReport.user_id == user_id,
            TrackReport.created_at >= since,
        )
    )) or 0)


async def list_reports(
    s: AsyncSession,
    *,
    status: Literal["open", "resolved", "dismissed", "all"],
    limit: int,
) -> list[TrackReport]:
    q = select(TrackReport).order_by(TrackReport.created_at.desc(), TrackReport.id.desc()).limit(limit)
    if status != "all":
        q = q.where(TrackReport.status == status)
    return list((await s.scalars(q)).all())


async def tracks_by_ids(s: AsyncSession, track_ids: Iterable[int]) -> dict[int, Track]:
    ids = list(track_ids)
    if not ids:
        return {}
    return {t.id: t for t in (await s.scalars(select(Track).where(Track.id.in_(ids)))).all()}


async def pending_uploads(s: AsyncSession, *, limit: int) -> list[Track]:
    reviewed_keys = select(TidyAsked.key).where(TidyAsked.key.like("upload_review:%"))
    return list((await s.scalars(
        select(Track)
        .where(
            Track.personal_only.is_(True),
            func.concat("upload_review:", Track.id).not_in(reviewed_keys),
        )
        .order_by(Track.created_at.desc(), Track.id.desc())
        .limit(limit)
    )).all())


async def mark_upload_reviewed(s: AsyncSession, track_id: int, *, at: datetime) -> None:
    await s.execute(
        pg_insert(TidyAsked).values(key=f"upload_review:{track_id}", at=at).on_conflict_do_nothing()
    )
