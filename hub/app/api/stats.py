"""«Статистика» (app/stats.py): the page, the numbers of the «Прослушивания» column, the history of Spotify."""

from __future__ import annotations

import asyncio
import zipfile

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app import stats
from app.api.schemas.insights import InsightsListeningOut
from app.auth import current_user
from app.db import get_session
from app.insights import analytics
from app.models.accounts import User
from app.models.base import utcnow
from app.schema import Schema

router = APIRouter(prefix="/api/stats", tags=["stats"])

MAX_UPLOAD_BYTES = 500 * 1024 * 1024


class StatsImportOut(Schema):
    found: int  # listens in the files
    added: int
    duplicates: int  # already there
    linked: int  # of the added: tracks the library has
    outside: int  # of the added: only in the statistics
    listens: int  # of the added: 30 seconds and longer


async def _target(s: AsyncSession, viewer: User, user_id: int | None) -> User:
    try:
        return await stats.resolve_target_user(s, viewer, user_id)
    except stats.StatsAccessError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.get("")
async def page(period: stats.StatsPeriod = "month",
               by: str = Query("plays", pattern="^(plays|time)$"), tz: str = Query("UTC", max_length=64),
               limit: int = Query(5, ge=1, le=500), user_id: int | None = Query(None, ge=1),
               user: User = Depends(current_user),
               s: AsyncSession = Depends(get_session, scope="function")) -> stats.StatsOut:
    target = await _target(s, user, user_id)
    return await stats.overview(s, target.id, period=period, by=by, timezone=tz, limit=limit)


@router.get("/listening", response_model=InsightsListeningOut)
async def listening_details(
    period: stats.StatsPeriod = "month",
    tz: str = Query("UTC", max_length=64),
    user_id: int | None = Query(None, ge=1),
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> InsightsListeningOut:
    target = await _target(s, user, user_id)
    now = utcnow()
    start, end, zone_name = stats.period_dates(period, tz, now)
    data = await analytics.listening(s, target, start, end, zone_name, now)
    return InsightsListeningOut.model_validate(data)


@router.get("/counts")
async def counts(user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")) -> dict[str, int]:
    """Navidrome song id -> listens in all the time."""
    return await stats.counts(s, user.id)


class AutoListOut(Schema):
    kind: str
    title: str
    items: list[stats.AutoSong]  # the most listened first


@router.get("/auto/{kind}")
async def auto(kind: str, user: User = Depends(current_user),
               s: AsyncSession = Depends(get_session, scope="function")) -> AutoListOut:
    """An «автоплейлист» (top-month / top-year / top-all / forgotten): the songs of its rule, as they are now."""
    if kind not in stats.AUTO:
        raise HTTPException(404, "Такого автоплейлиста нет")
    return AutoListOut(kind=kind, title=stats.AUTO[kind][0], items=await stats.auto(s, user.id, kind))


@router.get("/track")
async def track(nd_song_id: str = Query(min_length=1, max_length=64), user: User = Depends(current_user),
                s: AsyncSession = Depends(get_session, scope="function")) -> stats.StatsTrackOut:
    """One song's listens: all the time, the first and the last, the last 8 weeks."""
    return await stats.track(s, user.id, nd_song_id)


@router.post("/import", response_model=StatsImportOut)
async def import_history(files: list[UploadFile] = File(...), user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    """Spotify's history: the archive it sends (.zip) or the .json files of it."""
    if sum(f.size or 0 for f in files) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Файлы слишком большие")
    try:
        rows = await asyncio.to_thread(stats.parse_history, [(f.filename or "file", f.file) for f in files])
    except (ValueError, zipfile.BadZipFile) as e:
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "Архив повреждён") from e
    if not rows:
        raise HTTPException(400, "В файлах нет истории прослушиваний Spotify. Нужны файлы Streaming_History_Audio_….json "
                                 "(или весь архив целиком).")
    out = await stats.import_history(s, user.id, rows)
    await s.commit()
    return StatsImportOut(**out)


class ForgottenOut(Schema):
    ok: bool = True
    removed: int  # listens of the history that went


@router.delete("/import")
async def forget(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> ForgottenOut:
    """The imported history is gone; what was listened to here stays."""
    removed = await stats.forget_history(s, user.id)
    await s.commit()
    return ForgottenOut(removed=removed)
