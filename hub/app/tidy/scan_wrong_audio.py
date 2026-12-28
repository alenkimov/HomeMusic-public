"""Tidy audit of already-downloaded library files against official 30s catalog previews.

Compares a bounded batch of unchecked main `TrackFile` rows against the track's catalog preview via Chromaprint
(`verify.preview_likeness`). Files whose sound clearly disagrees (`< verify.PREVIEW_WRONG`) are offered as
`wrong_file` proposals so the listener can replace them via «Найти другой файл» or confirm them as correct.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import activity, background_policy
from app.db import session_scope
from app.events import bus
from app.library import acoustic, verify, vocal_candidates
from app.library.layout import library_abs
from app.lyrics import vocal_math
from app.models.base import utcnow
from app.models.library import Track, TrackAudioAnalysis, TrackFile
from app.models.lyrics import Lyrics, LyricText
from app.models.tidy import TidyProposal
from app.tidy import auto_replace_audio, kinds
from app.tidy.scan_subjects import albums_of, track_show, with_open_proposal

log = logging.getLogger(__name__)
BATCH_LIMIT = 20
CONCURRENCY = 2


async def scan_lyrics_mismatch(s: AsyncSession, *, limit: int = BATCH_LIMIT) -> int:
    """Flag main library files whose Whisper vocals clearly contradict multi-source consensus/manual lyrics,
    even when the track has no official catalog preview reference."""
    busy = await with_open_proposal(s, kind="wrong_file")
    rows = (await s.execute(
        select(Track, TrackFile, TrackAudioAnalysis)
        .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .join(TrackAudioAnalysis, TrackAudioAnalysis.file_uid == TrackFile.uid)
        .join(Lyrics, Lyrics.track_id == Track.id)
        .outerjoin(LyricText, LyricText.id == Lyrics.text_id)
        .where(
            Lyrics.kind != "none",
            Lyrics.source != "whisper",
            TrackAudioAnalysis.vocal_ratio >= vocal_math.MIN_VOCAL_RATIO_WRONG,
            or_(
                and_(LyricText.vocal_match.is_not(None), LyricText.vocal_match < vocal_math.SIMILARITY_WRONG),
                and_(
                    TrackAudioAnalysis.lyrics_match_ratio.is_not(None),
                    TrackAudioAnalysis.lyrics_match_ratio < vocal_math.SIMILARITY_WRONG,
                ),
            ),
        )
        .order_by(TrackAudioAnalysis.checked_at.desc())
        .limit(limit * 3)
    )).all()
    if not rows:
        return 0

    flagged: list[tuple[Track, TrackFile, vocal_candidates.ConsensusMismatch]] = []
    for track, file, analysis in rows:
        if len(flagged) >= limit:
            break
        if ("track", track.id) in busy:
            continue
        if file.preview_likeness is not None and file.preview_likeness >= verify.PREVIEW_MATCH:
            continue
        w_lines = [
            str(item.get("text") or "")
            for item in (analysis.transcript_json or [])
            if isinstance(item, dict) and item.get("text")
        ]
        if not w_lines:
            continue
        target = await vocal_candidates.load_track_lyrics_target(s, track.id)
        if target is None or not target.is_consensus:
            continue
        vr = float(analysis.vocal_ratio) if analysis.vocal_ratio is not None else None
        mismatch = vocal_candidates.evaluate_consensus_mismatch(target, w_lines, vocal_ratio=vr)
        if mismatch is not None:
            flagged.append((track, file, mismatch))
    if not flagged:
        return 0

    albums = await albums_of(s, [t for t, _, _ in flagged])
    offered = 0
    for track, file, mismatch in flagged:
        offered += await kinds.offer(
            s,
            kind="wrong_file",
            subject_type="track",
            subject_id=track.id,
            was={"file_uid": file.uid},
            to={"action": "replace"},
            show={
                **track_show(track, albums),
                "file_uid": file.uid,
                "preview_sim": file.preview_likeness,
                "source": file.source,
                "bitrate_kbps": file.bitrate_kbps,
                "codec": file.codec,
            },
            by="rule",
            sure=False,
            why=vocal_candidates.format_consensus_wrong_file_why(mismatch, preview_sim=file.preview_likeness),
        )
    if offered:
        log.info("tidy: flagged %s library file(s) contradicting consensus lyrics", offered)
    return offered


async def scan(s: AsyncSession, *, limit: int = BATCH_LIMIT) -> int:
    """Check up to `limit` unchecked library files against catalog previews and consensus lyrics,
    offering `wrong_file` proposals.

    Prioritizes tracks involved in open `listen` proposals with `needs_preview_check=True` (100% likeness across
    conflicting version titles) before general unchecked files.
    """
    lyrics_offered = await scan_lyrics_mismatch(s, limit=limit)
    if not acoustic.available():
        return lyrics_offered
    busy = await with_open_proposal(s, kind="wrong_file")

    # Prioritize misfiled-version `listen` candidates first so conflicting 100%-likeness pairs get preview-verified.
    priority_rows = (await s.execute(
        select(TidyProposal.subject_id, TidyProposal.to_json["keep"].as_integer())
        .where(
            TidyProposal.kind == "listen",
            TidyProposal.state == "open",
            TidyProposal.show_json["needs_preview_check"].as_boolean().is_(True),
        )
    )).all()
    priority_ids = {int(i) for row in priority_rows for i in row if i is not None}

    rows: list[tuple[Track, TrackFile]] = []
    seen_tids: set[int] = set()
    if priority_ids:
        p_rows = (await s.execute(
            select(Track, TrackFile)
            .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
            .where(
                Track.id.in_(priority_ids),
                TrackFile.preview_checked_at.is_(None),
                or_(Track.ref.like("dz:%"), Track.ref.like("am:%"), Track.isrc.is_not(None)),
            )
            .limit(limit)
        )).all()
        for t, f in p_rows:
            rows.append((t, f))
            seen_tids.add(t.id)

    rem = limit - len(rows)
    if rem > 0:
        gen_q = (
            select(Track, TrackFile)
            .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
            .where(
                TrackFile.preview_checked_at.is_(None),
                or_(Track.ref.like("dz:%"), Track.ref.like("am:%"), Track.isrc.is_not(None)),
            )
            .order_by(TrackFile.id.desc())
            .limit(rem)
        )
        if seen_tids:
            gen_q = gen_q.where(Track.id.not_in(seen_tids))
        rows.extend((await s.execute(gen_q)).all())
    if not rows:
        return lyrics_offered

    candidates = [(t, f) for t, f in rows if ("track", t.id) not in busy]
    if not candidates:
        return lyrics_offered

    gate = asyncio.Semaphore(CONCURRENCY)

    async def check_one(track: Track, file: TrackFile) -> tuple[Track, TrackFile, float | None, str | None]:
        async with gate:
            path = library_abs(file.path)
            if not await asyncio.to_thread(path.is_file):
                return (track, file, None, None)
            cat = track.catalog if isinstance(track.catalog, dict) else {}
            prev_url = cat.get("preview_url") if isinstance(cat.get("preview_url"), str) else None
            preview = await verify.fetch_preview_ref(ref=track.ref, preview_url=prev_url, isrc=track.isrc)
            if preview is None:
                return (track, file, None, None)
            sim = await verify.preview_likeness(path, preview)
            return (track, file, sim, preview.source)

    checked = await asyncio.gather(*(check_one(t, f) for t, f in candidates))
    now = utcnow()
    mismatched: list[tuple[Track, TrackFile, float, str]] = []
    for track, file, sim, source in checked:
        file.preview_checked_at = now
        if sim is not None:
            file.preview_likeness = sim
            if sim < verify.PREVIEW_WRONG:
                mismatched.append((track, file, sim, source or "catalog"))
    await s.flush()
    if not mismatched:
        return lyrics_offered

    albums = await albums_of(s, [t for t, _, _, _ in mismatched])
    offered = 0
    for track, file, sim, source in mismatched:
        pct = round(sim * 100)
        show = {
            **track_show(track, albums),
            "file_uid": file.uid,
            "preview_sim": sim,
            "preview_source": source,
            "source": file.source,
            "bitrate_kbps": file.bitrate_kbps,
            "codec": file.codec,
        }
        offered += await kinds.offer(
            s,
            kind="wrong_file",
            subject_type="track",
            subject_id=track.id,
            was={"file_uid": file.uid},
            to={"action": "replace"},
            show=show,
            by="rule",
            sure=False,
            why=f"Запись не совпадает с превью каталога ({pct}%): возможно, скачан другой трек",
        )
    if offered:
        log.info("tidy: flagged %s library file(s) not matching their catalog preview", offered)
    return lyrics_offered + offered


async def loop() -> None:
    """Dedicated background worker loop checking unchecked library files against catalog previews."""
    await asyncio.sleep(120)
    while True:
        if await background_policy.sleep_until_allowed() is None:
            continue
        delay = 600
        try:
            if not acoustic.available():
                async with session_scope() as s:
                    lyrics_offered = await scan_lyrics_mismatch(s, limit=BATCH_LIMIT)
                if lyrics_offered:
                    bus.broadcast("tidy", {"kind": "checked"})
                    delay = 300 if activity.listening() else 120
                await asyncio.sleep(delay)
                continue
            async with session_scope() as s:
                before_unchecked = int(await s.scalar(
                    select(TrackFile.id)
                    .join(Track, Track.id == TrackFile.track_id)
                    .where(
                        TrackFile.main.is_(True),
                        TrackFile.preview_checked_at.is_(None),
                        or_(Track.ref.like("dz:%"), Track.ref.like("am:%"), Track.isrc.is_not(None)),
                    )
                    .limit(1)
                ) or 0)
            if before_unchecked:
                async with session_scope() as s:
                    offered = await scan(s, limit=BATCH_LIMIT)
                pace = 300 if activity.listening() else 120
                if offered:
                    bus.broadcast("tidy", {"kind": "checked"})
                    delay = pace
                else:
                    async with session_scope() as s:
                        still_same = int(await s.scalar(
                            select(TrackFile.id)
                            .join(Track, Track.id == TrackFile.track_id)
                            .where(
                                TrackFile.main.is_(True),
                                TrackFile.preview_checked_at.is_(None),
                                or_(Track.ref.like("dz:%"), Track.ref.like("am:%"), Track.isrc.is_not(None)),
                            )
                            .limit(1)
                        ) or 0)
                    delay = pace if (still_same and still_same != before_unchecked) else 600
            else:
                async with session_scope() as s:
                    lyrics_offered = await scan_lyrics_mismatch(s, limit=BATCH_LIMIT)
                if lyrics_offered:
                    bus.broadcast("tidy", {"kind": "checked"})
                    delay = 300 if activity.listening() else 120
            if not activity.listening():
                replaced = await auto_replace_audio.replace_confirmed_bad_files(
                    limit=3, respect_listening=True,
                )
                if replaced:
                    delay = min(delay, 120)
        except (OSError, RuntimeError, ValueError, SQLAlchemyError):
            log.exception("wrong_audio background loop failed")
            delay = 300
        await asyncio.sleep(delay)
