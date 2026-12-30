"""Background extraction of DSP audio features (BPM and musical key) via `embedder /features`."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from app import activity, audit
from app.db import session_scope
from app.mixes import embedder
from app.models.base import utcnow
from app.models.library import TrackFile
from app.models.system import AppSetting

log = logging.getLogger(__name__)

FEATURES_ALGO_VERSION = "beat_this_edma_v1"
ALGO_SETTING_KEY = "audio_features_algo_version"
BATCH_SIZE = 40
ACTIVE_BATCH_SIZE = 10
REFRESH = timedelta(days=180)
RETRY = timedelta(days=3)


async def ensure_algo_version() -> int:
    """Clear pre-Beat-This!/EDMA BPM & key rows once when `FEATURES_ALGO_VERSION` advances."""
    async with session_scope() as s:
        row = await s.get(AppSetting, ALGO_SETTING_KEY)
        current = row.value_json.get("version") if row is not None and isinstance(row.value_json, dict) else None
        if current == FEATURES_ALGO_VERSION:
            return 0
        reset_ids = (await s.scalars(
            update(TrackFile)
            .where(TrackFile.features_checked_at.is_not(None))
            .values(bpm=None, musical_key=None, features_checked_at=None)
            .returning(TrackFile.id)
        )).all()
        reset_count = len(reset_ids)
        payload: dict[str, object] = {"version": FEATURES_ALGO_VERSION, "reset_at": utcnow().isoformat()}
        if row is None:
            s.add(AppSetting(key=ALGO_SETTING_KEY, value_json=payload))
        else:
            row.value_json = payload
    log.info(
        "audio_features: algo %s queued %d track files for BPM/key recalculation",
        FEATURES_ALGO_VERSION,
        reset_count,
    )
    return reset_count


async def extract_batch(limit: int | None = None) -> int:
    """Compute BPM and musical key for a batch of library files."""
    if not embedder.configured():
        return 0
    if limit is None:
        limit = ACTIVE_BATCH_SIZE if activity.listening() else BATCH_SIZE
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
    await asyncio.sleep(5)
    algo_checked = False
    down_logged = False
    while True:
        delay = 600.0
        try:
            if not algo_checked:
                await ensure_algo_version()
                algo_checked = True
            listening = activity.listening()
            batch_limit = ACTIVE_BATCH_SIZE if listening else BATCH_SIZE
            n = await extract_batch(limit=batch_limit)
            down_logged = False
            if n >= batch_limit:
                delay = 15.0 if listening else 1.5
            elif n > 0:
                delay = 60.0
        except embedder.EmbedderDown as e:
            if not down_logged:
                log.info("audio_features: embedder unavailable (%s); will retry later", e)
                down_logged = True
            delay = 300.0
        except (OSError, RuntimeError, ValueError, SQLAlchemyError):
            log.exception("audio_features failed")
            delay = 300.0
        await asyncio.sleep(delay)
