"""Background extraction of DSP audio features (BPM and musical key) via `embedder /features`."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from app import audit
from app.db import session_scope
from app.mixes import embedder
from app.models.base import utcnow
from app.models.library import TrackFile

log = logging.getLogger(__name__)

BATCH_SIZE = 20
REFRESH = timedelta(days=180)
RETRY = timedelta(days=3)


async def extract_batch(limit: int = BATCH_SIZE) -> int:
    """Compute BPM and musical key for a batch of library files."""
    if not embedder.configured():
        return 0
    now = utcnow()
    due = or_(TrackFile.features_checked_at.is_(None), TrackFile.features_checked_at <= now - REFRESH)
    async with session_scope() as s:
        rows = (await s.execute(
            select(TrackFile.id, TrackFile.uid, TrackFile.path)
            .where(TrackFile.main.is_(True), due)
            .order_by(TrackFile.features_checked_at.asc().nulls_first(), TrackFile.id.desc())
            .limit(limit)
        )).all()
    if not rows:
        return 0

    items = [{"key": uid, "path": path} for _fid, uid, path in rows]
    async with embedder.EmbedderClient() as client:
        out = await client.features(items)

    failed = set(out.failed)
    async with session_scope() as s:
        ids = [fid for fid, _uid, _path in rows]
        files = {f.uid: f for f in await s.scalars(select(TrackFile).where(TrackFile.id.in_(ids)))}
        for _fid, uid, _path in rows:
            f = files.get(uid)
            if f is None:
                continue
            if uid in failed or uid not in out.results:
                f.features_checked_at = now - REFRESH + RETRY
                continue
            feat = out.results[uid]
            diff: dict[str, object] = {}
            if feat.bpm != f.bpm and feat.bpm is not None:
                diff["bpm"] = [f.bpm, feat.bpm]
            if feat.musical_key != f.musical_key and feat.musical_key is not None:
                diff["musical_key"] = [f.musical_key, feat.musical_key]
            f.bpm = feat.bpm
            f.musical_key = feat.musical_key
            f.features_checked_at = now
            if diff:
                audit.record(
                    s, "track", f.track_id, category="tags", kind="audio.analyzed",
                    diff=diff,
                    reason="Определены темп (BPM) и тональность по аудио",
                    actor_kind="ai", actor_label="Анализ аудио (BPM/Key)",
                )
    return len(rows)


async def loop() -> None:
    """Gentle background loop extracting BPM & musical key while embedder is reachable."""
    await asyncio.sleep(45)
    down_logged = False
    while True:
        delay = 600
        try:
            n = await extract_batch()
            down_logged = False
            if n >= BATCH_SIZE:
                delay = 10
            elif n > 0:
                delay = 60
        except embedder.EmbedderDown as e:
            if not down_logged:
                log.info("audio_features: embedder unavailable (%s); will retry later", e)
                down_logged = True
            delay = 300
        except (OSError, RuntimeError, ValueError, SQLAlchemyError):
            log.exception("audio_features failed")
            delay = 300
        await asyncio.sleep(delay)
