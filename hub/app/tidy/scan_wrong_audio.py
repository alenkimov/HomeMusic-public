"""Tidy audit of already-downloaded library files against official 30s catalog previews.

Compares a bounded batch of unchecked main `TrackFile` rows against the track's catalog preview via Chromaprint
(`verify.preview_likeness`). Files whose sound clearly disagrees (`< verify.PREVIEW_WRONG`) are offered as
`wrong_file` proposals so the listener can replace them via «Найти другой файл» or confirm them as correct.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import acoustic, verify
from app.library.layout import library_abs
from app.models.base import utcnow
from app.models.library import Track, TrackFile
from app.tidy import kinds
from app.tidy.scan_subjects import albums_of, track_show, with_open_proposal

log = logging.getLogger(__name__)
BATCH_LIMIT = 40


async def scan(s: AsyncSession, *, limit: int = BATCH_LIMIT) -> int:
    """Check up to `limit` unchecked library files against catalog previews and offer `wrong_file` proposals."""
    if not acoustic.available():
        return 0
    busy = await with_open_proposal(s, "wrong_file")
    rows = (await s.execute(
        select(Track, TrackFile)
        .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .where(
            TrackFile.preview_checked_at.is_(None),
            or_(Track.ref.like("dz:%"), Track.ref.like("am:%"), Track.isrc.is_not(None)),
        )
        .order_by(TrackFile.id.desc())
        .limit(limit)
    )).all()
    if not rows:
        return 0

    candidates = [(t, f) for t, f in rows if ("track", t.id) not in busy]
    if not candidates:
        return 0

    gate = asyncio.Semaphore(3)

    async def check_one(track: Track, file: TrackFile) -> tuple[Track, TrackFile, float | None, str | None]:
        async with gate:
            path = library_abs(file.path)
            if not path.is_file():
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
        return 0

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
    return offered
