"""Live background status for GPU audio intelligence (vocal/Whisper, moods, BPM/Key) shown in «Наведение порядка»."""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import pairwise
from statistics import median
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.events import bus
from app.mixes import embedder
from app.models.base import utcnow
from app.models.library import Track, TrackAudioAnalysis, TrackFile
from app.models.lyrics import LyricsVariant
from app.models.system import AppSetting
from app.models.tidy import TidyProposal
from app.tidy import kinds
from app.tidy.schemas import AudioIntelStatusOut

ACTIVE_MIN_INTERVAL_S = 1.0
ACTIVE_MAX_INTERVAL_S = 180.0


def compute_active_pace(timestamps: list[datetime], remaining: int) -> tuple[float | None, int | None]:
    """Estimate processing speed (tracks/hour) and ETA (minutes) strictly from active intervals,
    discarding idle/game pauses (> 3 min) so paused periods never inflate ETA to weeks."""
    if len(timestamps) < 2:
        return None, None
    ordered = sorted(timestamps)
    active = [
        dt
        for a, b in pairwise(ordered)
        if ACTIVE_MIN_INTERVAL_S <= (dt := (b - a).total_seconds()) <= ACTIVE_MAX_INTERVAL_S
    ]
    if len(active) < 2:
        return None, None
    per_track_s = float(median(active))
    rate = 3600.0 / per_track_s
    rate_per_hour = round(rate, 1)
    eta_minutes = max(1, round((remaining / rate) * 60.0)) if remaining > 0 and rate > 0.1 else None
    return rate_per_hour, eta_minutes
LIVE_KEY = "audio_intel_live"
EVENT = "audio_intel"
LiveState = Literal["working", "paused_gpu", "idle", "done", "off"]


async def set_live(
    state: Literal["working", "paused_gpu", "idle"],
    *,
    artist: str | None = None,
    title: str | None = None,
    note: str | None = None,
) -> None:
    """Persist the worker's current GPU audio analysis state and broadcast an SSE tick."""
    payload: dict[str, object] = {
        "state": state,
        "artist": artist,
        "title": title,
        "note": note,
        "updated_at": utcnow().isoformat(),
    }
    async with session_scope() as s:
        row = await s.get(AppSetting, LIVE_KEY)
        if row is None:
            s.add(AppSetting(key=LIVE_KEY, value_json=payload))
        else:
            row.value_json = payload
    bus.broadcast(EVENT, payload)


async def snapshot(s: AsyncSession) -> AudioIntelStatusOut:
    """Compute a live snapshot of background vocal/mood/BPM progress and GPU worker state."""
    enabled = embedder.configured()
    now = utcnow()

    total_files = int(await s.scalar(
        select(func.count(TrackFile.id)).where(TrackFile.main.is_(True))
    ) or 0)

    vocal_row = (await s.execute(
        select(
            func.count(TrackAudioAnalysis.file_uid),
            func.count(TrackAudioAnalysis.file_uid).filter(TrackAudioAnalysis.vocal_ratio < 0.04),
            func.max(TrackAudioAnalysis.checked_at),
        )
    )).one()
    vocal_done = int(vocal_row[0] or 0)
    instrumental_count = int(vocal_row[1] or 0)
    last_at: datetime | None = vocal_row[2]

    moods_done = int(await s.scalar(
        select(func.count(TrackFile.id))
        .join(Track, Track.id == TrackFile.track_id)
        .where(TrackFile.main.is_(True), Track.moods_checked_at.is_not(None))
    ) or 0)

    bpm_done = int(await s.scalar(
        select(func.count(TrackFile.id)).where(TrackFile.main.is_(True), TrackFile.bpm.is_not(None))
    ) or 0)

    variant_counts = dict((await s.execute(
        select(LyricsVariant.source, func.count(LyricsVariant.id))
        .where(LyricsVariant.source.in_(("aligned", "whisper")))
        .group_by(LyricsVariant.source)
    )).all())
    aligned_count = int(variant_counts.get("aligned", 0))
    whisper_count = int(variant_counts.get("whisper", 0))

    proposal_counts = dict((await s.execute(
        select(TidyProposal.kind, func.count(TidyProposal.id))
        .where(kinds.visible_open(), TidyProposal.kind.in_(("wrong_lyrics", "censored_audio", "truncated_audio")))
        .group_by(TidyProposal.kind)
    )).all())
    wrong_lyrics_open = int(proposal_counts.get("wrong_lyrics", 0))
    censored_audio_open = int(proposal_counts.get("censored_audio", 0))
    truncated_audio_open = int(proposal_counts.get("truncated_audio", 0))

    # Measure active processing pace from recent consecutive intervals, discarding idle/game pauses (> 3 min).
    window_start = now - timedelta(hours=24)
    recent_ts = list(await s.scalars(
        select(TrackAudioAnalysis.checked_at)
        .where(TrackAudioAnalysis.checked_at >= window_start)
        .order_by(TrackAudioAnalysis.checked_at.desc())
        .limit(40)
    ))
    remaining = max(0, total_files - vocal_done)
    rate_per_hour, eta_minutes = compute_active_pace(recent_ts, remaining)

    live_row = await s.get(AppSetting, LIVE_KEY)
    live = dict(live_row.value_json) if live_row is not None and isinstance(live_row.value_json, dict) else {}
    updated_raw = live.get("updated_at")
    updated_at: datetime | None = None
    if isinstance(updated_raw, str) and updated_raw:
        try:
            updated_at = datetime.fromisoformat(updated_raw)
        except ValueError:
            updated_at = None

    current_artist: str | None = None
    current_title: str | None = None
    note: str | None = None
    state: LiveState = "off"

    if not enabled:
        state = "off"
    elif total_files > 0 and vocal_done >= total_files:
        state = "done"
    else:
        raw_state = str(live.get("state") or "")
        fresh_work = updated_at is not None and (now - updated_at) <= timedelta(minutes=4)
        fresh_pause = updated_at is not None and (now - updated_at) <= timedelta(minutes=10)
        if raw_state == "working" and fresh_work:
            state = "working"
            current_artist = str(live.get("artist") or "") or None
            current_title = str(live.get("title") or "") or None
        elif raw_state == "paused_gpu" and fresh_pause:
            state = "paused_gpu"
            note = str(live.get("note") or "") or "Видеокарта занята — модели выгружены, анализ продолжится автоматически"
        elif last_at is not None and (now - last_at) <= timedelta(seconds=90):
            state = "working"
        else:
            state = "idle"
            if fresh_pause and isinstance(live.get("note"), str) and live["note"]:
                note = live["note"]

    return AudioIntelStatusOut(
        enabled=enabled,
        state=state,
        note=note,
        current_artist=current_artist,
        current_title=current_title,
        total_files=total_files,
        vocal_done=vocal_done,
        moods_done=moods_done,
        bpm_done=bpm_done,
        aligned_count=aligned_count,
        whisper_count=whisper_count,
        instrumental_count=instrumental_count,
        wrong_lyrics_open=wrong_lyrics_open,
        censored_audio_open=censored_audio_open,
        truncated_audio_open=truncated_audio_open,
        rate_per_hour=rate_per_hour,
        eta_minutes=eta_minutes,
        last_at=last_at,
    )
