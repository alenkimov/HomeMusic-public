"""Proposals about downloaded library files whose sound does not match the catalog preview (`wrong_file`)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounts import User
from app.models.base import utcnow
from app.models.library import TrackFile
from app.models.tidy import TidyProposal
from app.tidy.outcome import After, Changed


async def wrong_file_now(s: AsyncSession, p: TidyProposal) -> dict[str, object] | None:
    """Still open while the track's main file is the same `file_uid` that failed the catalog preview check."""
    file_uid = str((p.was_json or {}).get("file_uid") or "")
    if not file_uid:
        return None
    row = (await s.execute(
        select(TrackFile.uid).where(TrackFile.track_id == p.subject_id, TrackFile.main.is_(True))
    )).scalar_one_or_none()
    if row != file_uid:
        return None
    return {"file_uid": file_uid}


async def wrong_file_apply(s: AsyncSession, user: User, p: TidyProposal, after: After,
                           skip: frozenset[str]) -> dict[str, object]:
    """Listener confirmed the file is in fact the right recording: mark preview likeness as verified."""
    file_uid = str((p.was_json or {}).get("file_uid") or "")
    row = (await s.execute(
        select(TrackFile).where(TrackFile.track_id == p.subject_id, TrackFile.uid == file_uid)
    )).scalar_one_or_none()
    if row is None:
        raise Changed("Файл трека уже изменился")
    prev = row.preview_likeness
    row.preview_likeness = 1.0
    row.preview_checked_at = utcnow()
    await s.flush()
    return {"file_uid": file_uid, "prev_likeness": prev}


async def wrong_file_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    undo = p.undo_json or {}
    file_uid = str(undo.get("file_uid") or "")
    if not file_uid:
        return
    row = (await s.execute(
        select(TrackFile).where(TrackFile.track_id == p.subject_id, TrackFile.uid == file_uid)
    )).scalar_one_or_none()
    if row is not None:
        prev = undo.get("prev_likeness")
        row.preview_likeness = float(prev) if isinstance(prev, (int, float)) else None
