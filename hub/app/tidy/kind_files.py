"""Proposals about downloaded library files whose sound does not match the catalog preview (`wrong_file`)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import files as library_files
from app.library import upgrade
from app.lyrics import archive
from app.models.accounts import User
from app.models.base import utcnow
from app.models.downloads import Upgrade
from app.models.library import LibraryEvent, TrackAudioAnalysis, TrackFile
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


async def _revert_replaced_file(
    s: AsyncSession, user: User, track_id: int, undo: dict[str, object], after: After,
) -> None:
    file_uid = str(undo.get("file_uid") or "")
    restored = False
    upg_id = undo.get("upgrade_id")
    if isinstance(upg_id, int):
        upg = await s.get(Upgrade, upg_id)
        if upg is not None and upg.state == "replaced":
            try:
                await upgrade.revert(s, upg, user.id)
                restored = True
            except ValueError as e:
                raise Changed(str(e)) from e
    if not restored:
        ev_id = undo.get("was_event_id")
        ev = await s.get(LibraryEvent, ev_id) if isinstance(ev_id, int) else None
        if ev is None or library_files.kept(ev) is None:
            raise Changed("Прежнего файла уже нет в корзине — он хранится 30 дней")
        current = await library_files.main_of(s, track_id)
        await library_files.restore(s, ev, why="revert", user_id=user.id)
        if current is not None and current.uid != file_uid:
            await library_files.trash(s, current, why="revert", user_id=user.id)
    if file_uid and "prev_likeness" in undo:
        restored_row = (await s.execute(
            select(TrackFile).where(TrackFile.track_id == track_id, TrackFile.uid == file_uid)
        )).scalar_one_or_none()
        if restored_row is not None:
            prev_lk = undo.get("prev_likeness")
            restored_row.preview_likeness = float(prev_lk) if isinstance(prev_lk, (int, float)) else None
    after.scan = True


async def wrong_file_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    undo = p.undo_json or {}
    if undo.get("replaced"):
        await _revert_replaced_file(s, user, p.subject_id, undo, after)
        await s.flush()
        return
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
    if undo.get("replaced"):
        await _revert_replaced_file(s, user, p.subject_id, undo, after)
    if not file_uid:
        return
    row = await s.get(TrackAudioAnalysis, file_uid)
    if row is not None and isinstance(undo.get("prev_hits"), list):
        row.censor_hits_json = undo["prev_hits"]
    await s.flush()


async def truncated_audio_now(s: AsyncSession, p: TidyProposal) -> dict[str, object] | None:
    """Open while the track still plays the same `file_uid` that appears truncated against its lyrics."""
    return await wrong_file_now(s, p)


async def truncated_audio_apply(s: AsyncSession, user: User, p: TidyProposal, after: After,
                                skip: frozenset[str]) -> dict[str, object]:
    """Listener confirmed this shortened recording is intentional: keep as-is (proposal key prevents re-asking)."""
    return {"file_uid": str((p.was_json or {}).get("file_uid") or "")}


async def truncated_audio_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    undo = p.undo_json or {}
    if undo.get("replaced"):
        await _revert_replaced_file(s, user, p.subject_id, undo, after)
        await s.flush()


def acquired_after_proposal(acquired_at: datetime | None, created_at: datetime | None) -> bool:
    if acquired_at is None or created_at is None:
        return False
    if (acquired_at.tzinfo is None) != (created_at.tzinfo is None):
        return acquired_at.replace(tzinfo=None) > created_at.replace(tzinfo=None)
    return acquired_at > created_at


async def wrong_lyrics_now(s: AsyncSession, p: TidyProposal) -> dict[str, object] | None:
    """Open while the track still holds the same lyrics AND the same main recording that disagreed with them."""
    row = await s.get(Lyrics, p.subject_id)
    if row is None or row.kind == "none":
        return None
    main_file = (await s.execute(
        select(TrackFile).where(TrackFile.track_id == p.subject_id, TrackFile.main.is_(True))
    )).scalar_one_or_none()
    if main_file is None:
        return None
    ana = await s.get(TrackAudioAnalysis, main_file.uid)
    if ana is not None and ana.lyrics_match_ratio is not None and ana.lyrics_match_ratio >= 0.40:
        return None
    if "file_uid" in (p.was_json or {}):
        return {"hash": kind_common.text_hash(row), "variant_id": row.variant_id, "file_uid": main_file.uid}
    if acquired_after_proposal(main_file.acquired_at, p.created_at):
        return None
    return {"hash": kind_common.text_hash(row), "variant_id": row.variant_id}


async def wrong_lyrics_apply(s: AsyncSession, user: User, p: TidyProposal, after: After,
                             skip: frozenset[str]) -> dict[str, object]:
    """Clear mismatched external lyrics so listeners are never shown wrong lyrics or raw Whisper transcripts."""
    row = await s.get(Lyrics, p.subject_id)
    if row is None or row.kind == "none":
        raise Changed("У трека уже нет текста")
    prev_variant = await archive.selected(s, row)
    undo_state: dict[str, object] = {
        "prev_variant_id": prev_variant.id if prev_variant else None,
        "prev_offset_ms": row.offset_ms,
        "prev_text_id": row.text_id,
        "prev_timing_id": row.timing_id,
        "prev_pinned": row.pinned,
    }
    to_payload = p.to_json or {}
    target_id = int(to_payload.get("variant_id") or 0)
    if not to_payload.get("clear") and target_id:
        variant = await s.get(LyricsVariant, target_id)
        if variant is not None and variant.track_id == p.subject_id and variant.source != "whisper":
            archive.activate(row, variant)
            await s.flush()
            return undo_state
    archive.activate(row, None)
    row.text_id = None
    row.timing_id = None
    row.offset_ms = 0
    row.search_text = None
    await s.flush()
    return undo_state


async def wrong_lyrics_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    undo = p.undo_json or {}
    prev_id = undo.get("prev_variant_id")
    row = await s.get(Lyrics, p.subject_id)
    if row is None or not isinstance(prev_id, int):
        raise Changed("Прежний вариант текста уже удалён")
    prev = await s.get(LyricsVariant, prev_id)
    if prev is None or prev.track_id != p.subject_id:
        raise Changed("Прежний вариант текста уже удалён")
    archive.activate(row, prev)
    if isinstance(undo.get("prev_offset_ms"), int):
        row.offset_ms = int(undo["prev_offset_ms"])
    if isinstance(undo.get("prev_text_id"), int) or undo.get("prev_text_id") is None:
        if "prev_text_id" in undo:
            row.text_id = int(undo["prev_text_id"]) if isinstance(undo["prev_text_id"], int) else None
    if isinstance(undo.get("prev_timing_id"), int) or undo.get("prev_timing_id") is None:
        if "prev_timing_id" in undo:
            row.timing_id = int(undo["prev_timing_id"]) if isinstance(undo["prev_timing_id"], int) else None
    if isinstance(undo.get("prev_pinned"), bool):
        row.pinned = bool(undo["prev_pinned"])
    await s.flush()
