"""Tidy audit of already-downloaded library files against official 30s catalog previews.

Compares a bounded batch of unchecked main `TrackFile` rows against the track's catalog preview via Chromaprint
(`verify.preview_likeness`). Files whose sound clearly disagrees (`< verify.PREVIEW_WRONG`) are offered as
`wrong_file` proposals so the listener can replace them via «Найти другой файл» or confirm them as correct.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import activity, background_policy
from app.db import session_scope
from app.events import bus
from app.library import acoustic, verify
from app.library.layout import library_abs
from app.models.base import utcnow
from app.models.library import Track, TrackFile
from app.models.tidy import TidyProposal
from app.tidy import auto_replace_audio, kinds
from app.tidy.scan_subjects import albums_of, track_show, with_open_proposal

log = logging.getLogger(__name__)
BATCH_LIMIT = 20
CONCURRENCY = 2


async def scan(s: AsyncSession, *, limit: int = BATCH_LIMIT) -> int:
    """Check up to `limit` unchecked library files against catalog previews and offer `wrong_file` proposals.

    Prioritizes tracks involved in open `listen` proposals with `needs_preview_check=True` (100% likeness across
    conflicting version titles) before general unchecked files.
    """
    if not acoustic.available():
        return 0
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
        return 0

    candidates = [(t, f) for t, f in rows if ("track", t.id) not in busy]
    if not candidates:
        return 0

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


async def loop() -> None:
    """Dedicated background worker loop checking unchecked library files against catalog previews."""
    await asyncio.sleep(120)
    while True:
        if await background_policy.sleep_until_allowed() is None:
            continue
        delay = 600
        try:
            if not acoustic.available():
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
