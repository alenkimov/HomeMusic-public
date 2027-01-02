"""Listener track reports («Сообщить о проблеме») and sandboxed upload moderation («Загрузки» in Tidy)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts, reports, vocal
from app.api.schemas.common import OkOut
from app.auth import current_user, ensure_perm, require_perm
from app.db import get_session
from app.events import bus
from app.jobs import vocal_align
from app.jobs.queue import notify
from app.jobs.scan_schedule import enqueue_scan
from app.library import editor
from app.library.cards import tracks_out
from app.library.files import mains
from app.library.schemas import NdSongOut
from app.lyrics import lab
from app.models.accounts import User
from app.models.base import utcnow
from app.models.library import Track
from app.models.tidy import ReportReason, ReportStatus, TrackReport
from app.schema import Schema

router = APIRouter(tags=["reports"])

DAILY_REPORT_LIMIT = 20

REASON_LABELS: dict[str, str] = {
    "bad_file": "Битый звук / не тот файл",
    "censored": "Цензура в аудио",
    "wrong_lyrics": "Ошибка в тексте",
    "lyrics_desync": "Рассинхрон караоке",
    "wrong_meta": "Неверные теги / дубликат",
    "other": "Другое",
}


class ReportContextIn(Schema):
    scope: Literal["line", "full"] = "full"
    line_index: int | None = None
    line_text: str | None = Field(default=None, max_length=240)
    line_ms: int | None = None
    audio_ms: int | None = None
    source: str | None = Field(default=None, max_length=40)
    timing_id: int | None = None
    offset_ms: int | None = None


class ReportIn(Schema):
    track_id: int
    reason: ReportReason
    comment: str | None = Field(default=None, max_length=300)
    context: ReportContextIn | None = None


class ReportDecisionIn(Schema):
    note: str | None = Field(default=None, max_length=300)


class ReportOut(Schema):
    id: int
    track_id: int
    reason: ReportReason
    reason_label: str
    comment: str | None = None
    context: dict[str, object] | None = None
    status: ReportStatus
    reporter_id: int
    reporter_name: str
    created_at: datetime
    resolved_by_name: str | None = None
    resolved_at: datetime | None = None
    resolution_note: str | None = None
    track: NdSongOut | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    source: str | None = None


class PendingUploadOut(Schema):
    track_id: int
    uploader_id: int | None = None
    uploader_name: str | None = None
    created_at: datetime
    track: NdSongOut
    codec: str | None = None
    bitrate_kbps: int | None = None
    size_bytes: int | None = None


@router.post("/api/reports", response_model=OkOut)
async def create_report(
    body: ReportIn,
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    """Any listener can flag a broken/censored file, karaoke desync, wrong lyrics, or wrong metadata."""
    track = await s.get(Track, body.track_id)
    if track is None:
        raise HTTPException(404, "Трек не найден")

    comment = (body.comment or "").strip()
    ctx_dict = body.context.model_dump(exclude_none=True) if body.context is not None else None
    now = utcnow()
    queued_realign = False

    if body.reason == "lyrics_desync":
        existing_desync = await reports.find_open_desync_report(s, track.id, user.id)
        if existing_desync is not None:
            recently_updated = (now - existing_desync.created_at) < timedelta(seconds=15)
            existing_desync.context_json = ctx_dict
            if comment:
                existing_desync.comment = comment
            existing_desync.created_at = now
        else:
            recently_updated = False
            since = now - timedelta(hours=24)
            recent_count = await reports.count_recent_reports(s, user.id, since)
            if recent_count >= DAILY_REPORT_LIMIT:
                raise HTTPException(429, f"Слишком много жалоб за сутки (лимит {DAILY_REPORT_LIMIT})")
            s.add(TrackReport(
                track_id=track.id,
                user_id=user.id,
                reason=body.reason,
                comment=comment,
                context_json=ctx_dict,
                status="open",
            ))
        line_text = (body.context.line_text or "").strip() if body.context else ""
        desync_note = f"Рассинхрон караоке: «{line_text[:80]}»" if line_text else "Жалоба на рассинхрон караоке"
        preview_ms = (
            body.context.line_ms
            if (body.context and body.context.line_ms is not None)
            else (body.context.audio_ms if body.context else None)
        )
        await lab.enqueue_custom_track(s, track.id, preview_ms=preview_ms, summary=desync_note)
        if not recently_updated:
            queued_realign = await vocal_align.enqueue_realign(s, track.id)
    else:
        if await reports.has_open_report(s, track.id, user.id):
            raise HTTPException(409, "Вы уже отправили жалобу на этот трек — модераторы её увидят")

        since = now - timedelta(hours=24)
        recent_count = await reports.count_recent_reports(s, user.id, since)
        if recent_count >= DAILY_REPORT_LIMIT:
            raise HTTPException(429, f"Слишком много жалоб за сутки (лимит {DAILY_REPORT_LIMIT})")

        s.add(TrackReport(
            track_id=track.id,
            user_id=user.id,
            reason=body.reason,
            comment=comment,
            context_json=ctx_dict,
            status="open",
        ))
    await s.commit()
    if body.reason == "lyrics_desync":
        if queued_realign:
            notify()
            vocal.request_wake()
        lab.request_wake()
    bus.broadcast("tidy", {"kind": "changed"})
    return OkOut()


@router.get("/api/reports", response_model=list[ReportOut])
async def list_reports(
    status: Literal["open", "resolved", "dismissed", "all"] = Query("open"),
    limit: int = Query(100, ge=1, le=200),
    user: User = Depends(require_perm("manage_tidy")),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> list[ReportOut]:
    rows = await reports.list_reports(s, status=status, limit=limit)
    if not rows:
        return []

    track_ids = list(dict.fromkeys(r.track_id for r in rows))
    tracks_map = await reports.tracks_by_ids(s, track_ids)
    ordered_tracks = [tracks_map[tid] for tid in track_ids if tid in tracks_map]
    drawn = await tracks_out(s, user, ordered_tracks) if ordered_tracks else []
    cards_map = {t.id: card for t, card in zip(ordered_tracks, drawn, strict=True)}
    files_map = await mains(s, track_ids)
    uids = {r.user_id for r in rows} | {r.resolved_by for r in rows if r.resolved_by is not None}
    names = await accounts.usernames(s, uids)

    out: list[ReportOut] = []
    for r in rows:
        f = files_map.get(r.track_id)
        out.append(ReportOut(
            id=r.id,
            track_id=r.track_id,
            reason=r.reason,
            reason_label=REASON_LABELS.get(r.reason, r.reason),
            comment=r.comment or None,
            context=r.context_json,
            status=r.status,
            reporter_id=r.user_id,
            reporter_name=names.get(r.user_id) or f"user #{r.user_id}",
            created_at=r.created_at,
            resolved_by_name=names.get(r.resolved_by) if r.resolved_by is not None else None,
            resolved_at=r.resolved_at,
            resolution_note=r.resolution_note,
            track=cards_map.get(r.track_id),
            codec=f.codec if f else None,
            bitrate_kbps=f.bitrate_kbps if f else None,
            source=f.source if f else None,
        ))
    return out


async def _set_report_status(
    s: AsyncSession,
    user: User,
    report_id: int,
    new_status: ReportStatus,
    note: str | None,
) -> OkOut:
    row = await s.get(TrackReport, report_id)
    if row is None:
        raise HTTPException(404, "Жалоба не найдена")
    row.status = new_status
    row.resolved_by = user.id
    row.resolved_at = utcnow()
    row.resolution_note = (note or "").strip() or None
    await s.commit()
    bus.broadcast("tidy", {"kind": "answered"})
    return OkOut()


@router.post("/api/reports/{report_id}/resolve", response_model=OkOut)
async def resolve_report(
    report_id: int,
    body: ReportDecisionIn | None = None,
    user: User = Depends(require_perm("manage_tidy")),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    return await _set_report_status(s, user, report_id, "resolved", body.note if body else None)


@router.post("/api/reports/{report_id}/dismiss", response_model=OkOut)
async def dismiss_report(
    report_id: int,
    body: ReportDecisionIn | None = None,
    user: User = Depends(require_perm("manage_tidy")),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    return await _set_report_status(s, user, report_id, "dismissed", body.note if body else None)


@router.get("/api/tidy/uploads", response_model=list[PendingUploadOut])
async def pending_uploads(
    limit: int = Query(100, ge=1, le=200),
    user: User = Depends(require_perm("manage_tidy")),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> list[PendingUploadOut]:
    """List sandboxed personal uploads (`Track.personal_only == True`) awaiting moderator review."""
    rows = await reports.pending_uploads(s, limit=limit)
    if not rows:
        return []

    drawn = await tracks_out(s, user, rows)
    files_map = await mains(s, [t.id for t in rows])
    uids = {t.created_by for t in rows if t.created_by is not None}
    names = await accounts.usernames(s, uids) if uids else {}

    out: list[PendingUploadOut] = []
    for t, card in zip(rows, drawn, strict=True):
        f = files_map.get(t.id)
        out.append(PendingUploadOut(
            track_id=t.id,
            uploader_id=t.created_by,
            uploader_name=names.get(t.created_by) if t.created_by is not None else None,
            created_at=t.created_at,
            track=card,
            codec=f.codec if f else None,
            bitrate_kbps=f.bitrate_kbps if f else None,
            size_bytes=f.size_bytes if f else None,
        ))
    return out


@router.post("/api/tidy/uploads/{track_id}/approve", response_model=OkOut)
async def approve_upload(
    track_id: int,
    user: User = Depends(require_perm("manage_tidy")),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    """Promote a personal upload into the shared public library."""
    t = await s.get(Track, track_id)
    if t is None:
        raise HTTPException(404, "Трек не найден")
    t.personal_only = False
    await enqueue_scan(s)
    await s.commit()
    notify()
    bus.broadcast("tidy", {"kind": "answered"})
    return OkOut()


@router.post("/api/tidy/uploads/{track_id}/keep-personal", response_model=OkOut)
async def keep_upload_personal(
    track_id: int,
    user: User = Depends(require_perm("manage_tidy")),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    """Leave the track in the uploader's personal sandbox and dismiss it from the review queue."""
    t = await s.get(Track, track_id)
    if t is None:
        raise HTTPException(404, "Трек не найден")
    await reports.mark_upload_reviewed(s, t.id, at=utcnow())
    await s.commit()
    bus.broadcast("tidy", {"kind": "answered"})
    return OkOut()


@router.delete("/api/tidy/uploads/{track_id}", response_model=OkOut)
async def reject_upload(
    track_id: int,
    user: User = Depends(require_perm("manage_tidy")),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    """Delete a spam/broken personal upload to the trash."""
    t = await s.get(Track, track_id)
    if t is None:
        raise HTTPException(404, "Трек не найден")
    if not t.personal_only:
        ensure_perm(user, "delete_files")
    await editor.trash_track(s, t, user.id)
    await enqueue_scan(s)
    await s.commit()
    notify()
    bus.broadcast("tidy", {"kind": "answered"})
    return OkOut()
