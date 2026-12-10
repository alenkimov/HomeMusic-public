"""Proposals about downloaded library files whose sound does not match the catalog preview (`wrong_file`)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.lyrics import archive
from app.models.accounts import User
from app.models.base import utcnow
from app.models.library import TrackAudioAnalysis, TrackFile
from app.models.lyrics import Lyrics, LyricsVariant
from app.models.tidy import TidyProposal
from app.tidy import kind_common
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


async def censored_audio_now(s: AsyncSession, p: TidyProposal) -> dict[str, object] | None:
    """Open while the track still plays the same `file_uid` where vocal censor cuts were detected."""
    return await wrong_file_now(s, p)


async def censored_audio_apply(s: AsyncSession, user: User, p: TidyProposal, after: After,
                               skip: frozenset[str]) -> dict[str, object]:
    """Listener chose to keep this file as-is: clear stored censor hits so it is not flagged again."""
    file_uid = str((p.was_json or {}).get("file_uid") or "")
    row = await s.get(TrackAudioAnalysis, file_uid)
    prev_hits = list(row.censor_hits_json) if row is not None else []
    if row is not None:
        row.censor_hits_json = []
        await s.flush()
    return {"file_uid": file_uid, "prev_hits": prev_hits}


async def censored_audio_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    undo = p.undo_json or {}
    file_uid = str(undo.get("file_uid") or "")
    if not file_uid:
        return
    row = await s.get(TrackAudioAnalysis, file_uid)
    if row is not None and isinstance(undo.get("prev_hits"), list):
        row.censor_hits_json = undo["prev_hits"]


async def truncated_audio_now(s: AsyncSession, p: TidyProposal) -> dict[str, object] | None:
    """Open while the track still plays the same `file_uid` that appears truncated against its lyrics."""
    return await wrong_file_now(s, p)


async def truncated_audio_apply(s: AsyncSession, user: User, p: TidyProposal, after: After,
                                skip: frozenset[str]) -> dict[str, object]:
    """Listener confirmed this shortened recording is intentional: keep as-is (proposal key prevents re-asking)."""
    return {"file_uid": str((p.was_json or {}).get("file_uid") or "")}


async def truncated_audio_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    return None


async def wrong_lyrics_now(s: AsyncSession, p: TidyProposal) -> dict[str, object] | None:
    """Open while the track still holds the same lyrics that disagreed with the vocal track."""
    row = await s.get(Lyrics, p.subject_id)
    if row is None or row.kind == "none":
        return None
    return {"hash": kind_common.text_hash(row), "variant_id": row.variant_id}


async def wrong_lyrics_apply(s: AsyncSession, user: User, p: TidyProposal, after: After,
                             skip: frozenset[str]) -> dict[str, object]:
    """Switch the track's lyrics to the Whisper vocal transcript variant saved alongside the proposal."""
    row = await s.get(Lyrics, p.subject_id)
    if row is None:
        raise Changed("У трека уже нет текста")
    target_id = int((p.to_json or {}).get("variant_id") or 0)
    variant = await s.get(LyricsVariant, target_id)
    if variant is None or variant.track_id != p.subject_id:
        raise Changed("Расшифровка по аудио больше недоступна")
    prev_variant = await archive.selected(s, row)
    archive.activate(row, variant)
    await s.flush()
    return {"prev_variant_id": prev_variant.id if prev_variant else None}


async def wrong_lyrics_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    undo = p.undo_json or {}
    prev_id = undo.get("prev_variant_id")
    row = await s.get(Lyrics, p.subject_id)
    if row is None or not isinstance(prev_id, int):
        return
    prev = await s.get(LyricsVariant, prev_id)
    if prev is not None and prev.track_id == p.subject_id:
        archive.activate(row, prev)
        await s.flush()
