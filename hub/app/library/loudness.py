"""EBU R128 integrated loudness, sample peak, and leading/trailing silence boundaries via ffmpeg.

Measured in a single ffmpeg pass (`ebur128=peak=sample,silencedetect=n=-60dB:d=0.25`) on import and gently
backfilled for existing library files obeying `app.background_policy`.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app import background_policy
from app.db import session_scope
from app.library import probe
from app.library.layout import library_abs
from app.library.probe import (
    MAX_TRIM_SHARE as MAX_TRIM_SHARE,
)
from app.library.probe import (
    SILENCE_MIN_S as SILENCE_MIN_S,
)
from app.library.probe import (
    SILENCE_NOISE_DB as SILENCE_NOISE_DB,
)
from app.library.probe import (
    LoudnessInfo as LoudnessInfo,
)
from app.library.probe import (
    parse_loudness_stderr as parse_loudness_stderr,
)
from app.models.base import utcnow
from app.models.library import TrackFile

log = logging.getLogger(__name__)

BATCH_SIZE = 10


async def analyze(path: Path | str, *, duration_s: float | None = None, timeout: float = 90.0) -> LoudnessInfo:
    """Measure integrated LUFS, sample peak, and leading/trailing silence boundaries of an audio file."""
    p = Path(path)
    if not p.is_file():
        return LoudnessInfo()
    flt = f"ebur128=peak=sample:framelog=quiet,silencedetect=n={SILENCE_NOISE_DB}dB:d={SILENCE_MIN_S}"
    code, _out, err = await probe._run(
        probe.ffmpeg_bin(),
        "-nostdin",
        "-hide_banner",
        "-i",
        str(p),
        "-vn",
        "-sn",
        "-dn",
        "-af",
        flt,
        "-f",
        "null",
        "-",
        timeout=timeout,
    )
    if code != 0:
        log.debug("loudness: ffmpeg exited %s for %s", code, p.name)
        return LoudnessInfo()
    return parse_loudness_stderr(err.decode("utf-8", "replace"), duration_s=duration_s)


async def backfill_batch(limit: int = BATCH_SIZE) -> int:
    """Compute EBU R128 + silence metrics for a batch of unanalyzed library files."""
    async with session_scope() as s:
        rows = (
            await s.execute(
                select(TrackFile.id, TrackFile.path)
                .where(TrackFile.main.is_(True), TrackFile.loudness_checked_at.is_(None))
                .order_by(TrackFile.id.desc())
                .limit(limit)
            )
        ).all()
    if not rows:
        return 0

    results: list[tuple[int, LoudnessInfo]] = []
    for file_id, rel_path in rows:
        try:
            info = await analyze(library_abs(rel_path))
        except (probe.ProbeError, TimeoutError, OSError, ValueError) as exc:
            log.debug("loudness: analyze failed for file %s: %r", file_id, exc)
            info = LoudnessInfo()
        results.append((file_id, info))

    now = utcnow()
    async with session_scope() as s:
        ids = [fid for fid, _ in results]
        files = {f.id: f for f in await s.scalars(select(TrackFile).where(TrackFile.id.in_(ids)))}
        for fid, info in results:
            f = files.get(fid)
            if f is None:
                continue
            f.loudness_lufs = info.loudness_lufs
            f.sample_peak = info.sample_peak
            f.music_start_ms = info.music_start_ms
            f.music_end_ms = info.music_end_ms
            f.loudness_checked_at = now
    return len(rows)


async def loop() -> None:
    """Gentle background loop backfilling EBU R128 loudness and silence trims for existing library files."""
    await asyncio.sleep(35)
    while True:
        policy = await background_policy.sleep_until_allowed()
        if policy is None:
            continue
        delay = 600
        try:
            n = await backfill_batch()
            if n >= BATCH_SIZE:
                delay = 8
            elif n > 0:
                delay = 60
        except (OSError, RuntimeError, ValueError, SQLAlchemyError):
            log.exception("loudness backfill failed")
            delay = 300
        await asyncio.sleep(delay)
