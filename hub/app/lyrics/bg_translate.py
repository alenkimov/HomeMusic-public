"""Gradual background lyrics translation and upgrade worker with GPU/game/embedder coordination.

Runs on the worker process (`hub-worker`). Keeps existing translations intact and served while slowly:
1. Upgrading outdated translations (legacy providers, `prompt_ver < PROMPT_VERSION`, or orphaned `source_sig` rows
   from cleaned lyrics), preserving any hand-edited lines (`edited_json`).
2. Translating remaining foreign-language library lyrics into `LYRICS_TRANSLATE_TARGET` (default `ru`).

Never overwrites human-sourced translations (`amalgama`, `genius`, `llm_human`) or current-prompt cloud/local LLM
rows. When the local GPU is busy, deterministic zero-LLM Amalgama lookups may still proceed politely.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import and_, case, exists, func, not_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app import activity, background_policy, relay
from app.ai import llm as ai_llm
from app.config import get_settings
from app.db import session_scope
from app.events import bus
from app.lyrics import human_translate, translate, translations
from app.mixes import embedder
from app.models.base import utcnow
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsTranslation
from app.models.plays import PlayEvent
from app.models.system import AppSetting
from app.tidy.audio_status import LIVE_KEY as AUDIO_LIVE_KEY

log = logging.getLogger(__name__)

BG_CFG_KEY = "lyrics_translate_bg"
BG_LIVE_KEY = "lyrics_translate_live"
EVENT = "lyrics_translate"

# GPU safety thresholds for local Ollama background work (MiB / %)
MAX_OTHER_GPU_MB = 2500
MAX_IDLE_GPU_UTIL = 40
MIN_FREE_GPU_MB_BEFORE_LOAD = 8500

LiveState = Literal[
    "working",
    "waiting_embedder",
    "paused_gpu",
    "waiting_model",
    "paused_user",
    "done",
    "idle",
    "off",
]

_skip_sigs: set[tuple[int, str, str]] = set()
_amalgama_missed_sigs: set[tuple[int, str, str]] = set()
_failed_until: dict[tuple[int, str], datetime] = {}
_bg_loaded = False
_wake_event: asyncio.Event | None = None
_mismatch_cursor_id = 0


def wake() -> None:
    if _wake_event is not None:
        _wake_event.set()


def request_wake() -> None:
    """Wake the background translation loop (locally and in the worker process)."""
    wake()
    relay.send("translate_wake")


@relay.on("translate_wake")
def _on_translate_wake(_msg: dict[str, object]) -> None:
    wake()


async def _sleep_or_wake(seconds: float) -> None:
    global _wake_event
    if _wake_event is None:
        _wake_event = asyncio.Event()
    _wake_event.clear()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(_wake_event.wait(), timeout=seconds)


@dataclass(frozen=True)
class BgStatus:
    configured: bool
    enabled: bool
    is_local: bool
    model: str
    target: str
    state: LiveState
    note: str | None
    current_artist: str | None
    current_title: str | None
    fresh: int
    outdated: int
    untranslated: int
    total: int
    rate_per_hour: float | None
    eta_minutes: int | None
    last_at: datetime | None


def _default_enabled() -> bool:
    if not ai_llm.lyrics_configured():
        return False
    base_url, _, _, _ = ai_llm.lyrics_config()
    return ai_llm.is_local(base_url)


async def is_enabled(s: AsyncSession) -> bool:
    row = await s.get(AppSetting, BG_CFG_KEY)
    if row is not None and isinstance(row.value_json, dict) and "enabled" in row.value_json:
        return bool(row.value_json["enabled"])
    return _default_enabled()


async def set_enabled(s: AsyncSession, enabled: bool) -> bool:
    row = await s.get(AppSetting, BG_CFG_KEY)
    payload = {"enabled": bool(enabled)}
    if row is None:
        s.add(AppSetting(key=BG_CFG_KEY, value_json=payload))
    else:
        row.value_json = payload
    if not enabled:
        base_url, _, model, _ = ai_llm.lyrics_config()
        if ai_llm.is_local(base_url) and model:
            await ai_llm.unload_ollama(base_url, model)
    return bool(enabled)


async def set_live(
    state: LiveState,
    *,
    artist: str | None = None,
    title: str | None = None,
    note: str | None = None,
) -> None:
    payload: dict[str, object] = {
        "state": state,
        "artist": artist,
        "title": title,
        "note": note,
        "updated_at": utcnow().isoformat(),
    }
    async with session_scope() as s:
        row = await s.get(AppSetting, BG_LIVE_KEY)
        if row is None:
            s.add(AppSetting(key=BG_LIVE_KEY, value_json=payload))
        else:
            row.value_json = payload
    bus.broadcast(EVENT, payload)


def _fresh_filter(target: str, model: str = "", tbl: type[LyricsTranslation] = LyricsTranslation):
    del model
    return and_(
        tbl.lang == target,
        or_(
            tbl.provider.in_(human_translate.HUMAN_PROVIDERS),
            and_(
                tbl.provider == "llm",
                tbl.prompt_ver >= translate.PROMPT_VERSION,
                tbl.model.is_not(None),
                tbl.model != "",
            ),
        ),
    )


def _line_count_matches(tbl: type[LyricsTranslation]):
    """Match translation line count against active `Lyrics` shape to catch cleaned/re-fetched orphaned rows."""
    plain = func.coalesce(Lyrics.plain, "")
    plain_lines = func.length(plain) - func.length(func.replace(plain, "\n", "")) + 1
    expected_lines = case(
        (
            and_(
                func.jsonb_typeof(Lyrics.lines_json) == "array",
                func.jsonb_array_length(Lyrics.lines_json) > 0,
            ),
            func.jsonb_array_length(Lyrics.lines_json),
        ),
        else_=plain_lines,
    )
    return and_(
        func.jsonb_typeof(tbl.lines_json) == "array",
        func.jsonb_array_length(tbl.lines_json) == expected_lines,
    )


def _foreign_sql_filter(target: str):
    """Fast SQL pre-filter for tracks whose active lyrics are likely not already in `target`."""
    base = and_(
        Lyrics.kind != "none",
        func.coalesce(Lyrics.source, "") != "instrumental",
        func.coalesce(Lyrics.search_text, "") != "",
    )
    if target == "ru":
        text = func.coalesce(Lyrics.search_text, "")
        cyr = func.length(func.regexp_replace(text, "[^а-яА-ЯёЁ]", "", "g"))
        uk = func.length(func.regexp_replace(text, "[^іїєґІЇЄҐ]", "", "g"))
        alpha = func.length(func.regexp_replace(text, "[^[:alpha:]]", "", "g"))
        return and_(base, alpha > 0, or_(cyr * 10 < alpha * 6, uk >= 3))
    return base


async def _audio_intel_working() -> bool:
    async with session_scope() as s:
        row = await s.get(AppSetting, AUDIO_LIVE_KEY)
        if row is None or not isinstance(row.value_json, dict):
            return False
        if row.value_json.get("state") != "working":
            return False
        updated_raw = row.value_json.get("updated_at")
        if not isinstance(updated_raw, str) or not updated_raw:
            return False
        try:
            updated_at = datetime.fromisoformat(updated_raw)
        except ValueError:
            return False
        return (utcnow() - updated_at) <= timedelta(minutes=3)


async def _unload_if_ours(base_url: str, model: str, *, reason: str) -> None:
    """Evict the local Ollama model only if this background worker loaded it."""
    global _bg_loaded
    if not _bg_loaded:
        return
    if await ai_llm.ollama_vram_mb(base_url) > 0:
        log.info("bg_translate: %s — unloading %s", reason, model)
        await ai_llm.unload_ollama(base_url, model)
    _bg_loaded = False


async def check_gpu_ready(base_url: str, model: str) -> tuple[LiveState | None, str | None]:
    """Verify local Ollama + GPU are free (no audio analysis, no game/3D workload)."""
    if not ai_llm.is_local(base_url):
        return None, None

    has_model = await ai_llm.ollama_has_model(base_url, model)
    if has_model is None:
        return "waiting_model", "Нет связи с локальным сервером Ollama"
    if not has_model:
        return "waiting_model", f"Модель {model} ещё не загружена в Ollama"

    if await _audio_intel_working():
        await _unload_if_ours(base_url, model, reason="audio intel active")
        return "waiting_embedder", "Ждёт завершения анализа аудио на GPU"

    if embedder.configured():
        try:
            async with embedder.EmbedderClient() as client:
                health = await client.health()
        except embedder.EmbedderDown:
            health = None
        if isinstance(health, dict):
            raw_q = health.get("queue")
            q = raw_q if isinstance(raw_q, dict) else {}
            embedder_busy = (
                bool(health.get("loaded"))
                or bool(health.get("vocal_loaded"))
                or bool(health.get("vocal_busy"))
                or int(q.get("queued") or 0) > 0
                or int(q.get("running") or 0) > 0
            )
            if embedder_busy:
                await _unload_if_ours(base_url, model, reason="embedder busy")
                return "waiting_embedder", "Ждёт освобождения GPU от анализа аудио"

            gpu = health.get("gpu")
            if isinstance(gpu, dict):
                used_mb = int(gpu.get("used_mb") or 0)
                free_mb = int(gpu.get("free_mb") or 0)
                util_pct = int(gpu.get("util_pct") or 0)
                ollama_mb = await ai_llm.ollama_vram_mb(base_url)
                other_mb = max(0, used_mb - ollama_mb)
                if (
                    other_mb > MAX_OTHER_GPU_MB
                    or util_pct > MAX_IDLE_GPU_UTIL
                    or (ollama_mb == 0 and free_mb < MIN_FREE_GPU_MB_BEFORE_LOAD)
                ):
                    await _unload_if_ours(
                        base_url,
                        model,
                        reason=f"yielding GPU (other={other_mb}MB util={util_pct}% free={free_mb}MB)",
                    )
                    return "paused_gpu", "Видеокарта занята — модель выгружена, перевод продолжится автоматически"
    return None, None


async def _check_candidate(
    s: AsyncSession,
    tid: int,
    target: str,
    model: str,
    now: datetime,
    exclude_sigs: set[tuple[int, str, str]] | None,
) -> tuple[int, bool] | None:
    until = _failed_until.get((tid, target))
    if until is not None and until > now:
        return None
    lyr = await s.get(Lyrics, tid)
    lines = translations.source_lines(lyr)
    text = "\n".join(lines)
    sig = translations.sig_of(lines)
    if not any(ch.isalpha() for ch in text) or translate.detect(text) == target:
        _skip_sigs.add((tid, target, sig))
        return None
    if (tid, target, sig) in _skip_sigs:
        return None
    if exclude_sigs is not None and (tid, target, sig) in exclude_sigs:
        return None
    exact = await s.get(LyricsTranslation, (tid, target, sig))
    if exact is not None and translations.is_fresh(exact, model):
        return None
    return tid, exact is not None


async def _scan_sig_mismatch(
    s: AsyncSession,
    target: str,
    model: str,
    now: datetime,
    exclude_sigs: set[tuple[int, str, str]] | None,
) -> tuple[int, bool] | None:
    """Bounded cursor sweep catching same-line-count `source_sig` orphans without loading all rows per tick."""
    global _mismatch_cursor_id
    batch_ids = (
        await s.execute(
            select(Lyrics.track_id)
            .where(
                Lyrics.kind != "none",
                func.coalesce(Lyrics.source, "") != "instrumental",
                Lyrics.track_id > _mismatch_cursor_id,
                exists(
                    select(LyricsTranslation.track_id).where(
                        LyricsTranslation.track_id == Lyrics.track_id,
                        LyricsTranslation.lang == target,
                    )
                ),
            )
            .order_by(Lyrics.track_id.asc())
            .limit(120)
        )
    ).scalars().all()
    if not batch_ids:
        _mismatch_cursor_id = 0
        return None
    _mismatch_cursor_id = int(batch_ids[-1])
    for tid in batch_ids:
        picked = await _check_candidate(s, tid, target, model, now, exclude_sigs)
        if picked is not None:
            return picked
    return None


async def _pick_next(
    s: AsyncSession,
    target: str,
    model: str,
    *,
    exclude_sigs: set[tuple[int, str, str]] | None = None,
) -> tuple[int, bool] | None:
    """Return `(track_id, is_upgrade)` for the highest-priority track needing translation for its active `source_sig`."""
    now = utcnow()
    activity_sq = (
        select(PlayEvent.track_id, func.max(PlayEvent.ts).label("last_ts"))
        .where(PlayEvent.track_id.is_not(None), PlayEvent.kind.in_(("like", "finish", "start")))
        .group_by(PlayEvent.track_id)
        .subquery()
    )

    lt_fresh = aliased(LyricsTranslation)
    has_fresh_matching = exists(
        select(lt_fresh.track_id).where(
            lt_fresh.track_id == Lyrics.track_id,
            _fresh_filter(target, model, lt_fresh),
            _line_count_matches(lt_fresh),
        )
    )
    stale_rows = (
        await s.execute(
            select(Lyrics.track_id)
            .join(
                LyricsTranslation,
                and_(
                    LyricsTranslation.track_id == Lyrics.track_id,
                    LyricsTranslation.lang == target,
                ),
            )
            .outerjoin(activity_sq, activity_sq.c.track_id == Lyrics.track_id)
            .where(
                Lyrics.kind != "none",
                func.coalesce(Lyrics.source, "") != "instrumental",
                not_(has_fresh_matching),
            )
            .order_by(
                activity_sq.c.last_ts.desc().nulls_last(),
                LyricsTranslation.updated_at.desc(),
                Lyrics.track_id.desc(),
            )
            .limit(80)
        )
    ).scalars().all()
    for tid in dict.fromkeys(stale_rows):
        picked = await _check_candidate(s, tid, target, model, now, exclude_sigs)
        if picked is not None:
            return picked

    has_any = exists(
        select(LyricsTranslation.track_id).where(
            LyricsTranslation.track_id == Lyrics.track_id,
            LyricsTranslation.lang == target,
        )
    )
    new_rows = (
        await s.execute(
            select(Lyrics.track_id)
            .outerjoin(activity_sq, activity_sq.c.track_id == Lyrics.track_id)
            .where(_foreign_sql_filter(target), not_(has_any))
            .order_by(activity_sq.c.last_ts.desc().nulls_last(), Lyrics.track_id.desc())
            .limit(80)
        )
    ).scalars().all()
    for tid in new_rows:
        picked = await _check_candidate(s, tid, target, model, now, exclude_sigs)
        if picked is not None:
            return picked

    return await _scan_sig_mismatch(s, target, model, now, exclude_sigs)


async def translate_one(track_id: int, target: str, *, is_upgrade: bool = False) -> bool:
    """Translate or upgrade one track's lyrics (Tier 1 human -> Tier 2 local LLM), preserving hand edits."""
    del is_upgrade
    async with session_scope() as s:
        track = await s.get(Track, track_id)
        lyr = await s.get(Lyrics, track_id)
        if track is None or lyr is None or lyr.kind == "none":
            return False
        lines = translations.source_lines(lyr)
        text = "\n".join(lines)
        sig = translations.sig_of(lines)
        if not any(ch.isalpha() for ch in text) or translate.detect(text) == target:
            _skip_sigs.add((track_id, target, sig))
            return False
        artist, title = track.artist, track.title

    await set_live("working", artist=artist, title=title)
    async with session_scope() as s:
        track = await s.get(Track, track_id)
        if track is None:
            return False
        res = await translations.get(
            s,
            track,
            target,
            force=True,
            provider=None,
            background=True,
        )
        return res.status == "ready"


async def try_amalgama_only(track_id: int, target: str) -> bool:
    """Opportunistic zero-LLM Amalgama-Lab lookup while local GPU is paused or busy."""
    if target != "ru":
        return False
    async with session_scope() as s:
        track = await s.get(Track, track_id)
        lyr = await s.get(Lyrics, track_id)
        if track is None or lyr is None or lyr.kind == "none":
            return False
        lines = translations.source_lines(lyr)
        sig = translations.sig_of(lines)
        artist = track.artist.split(",")[0].strip()
        title = track.title
    hit = await human_translate.find_amalgama_exact(lines, target, artist=artist, title=title)
    if hit is None:
        if len(_amalgama_missed_sigs) >= 4096:
            _amalgama_missed_sigs.clear()
        _amalgama_missed_sigs.add((track_id, target, sig))
        return False
    aligned, provider, model_tag = hit
    async with session_scope() as s:
        await translations.save_human_exact(s, track_id, target, lines, aligned, provider, model_tag)
    return True


def _resolve_live_state(
    *,
    configured: bool,
    enabled: bool,
    total: int,
    outdated: int,
    untranslated: int,
    live: dict[str, object],
    now: datetime,
) -> tuple[LiveState, str | None, str | None, str | None]:
    if not configured:
        return "off", None, None, None
    if not enabled:
        return "paused_user", "Фоновый перевод на паузе — переводы по кнопке в плеере работают как обычно", None, None
    if total > 0 and outdated == 0 and untranslated == 0:
        return "done", None, None, None
    updated_raw = live.get("updated_at")
    updated_at: datetime | None = None
    if isinstance(updated_raw, str) and updated_raw:
        try:
            updated_at = datetime.fromisoformat(updated_raw)
        except ValueError:
            updated_at = None
    raw_state = str(live.get("state") or "")
    fresh_work = updated_at is not None and (now - updated_at) <= timedelta(minutes=5)
    fresh_status = updated_at is not None and (now - updated_at) <= timedelta(minutes=10)
    if raw_state == "working" and fresh_work:
        return "working", None, str(live.get("artist") or "") or None, str(live.get("title") or "") or None
    if raw_state in ("waiting_embedder", "paused_gpu", "waiting_model") and fresh_status:
        return raw_state, str(live.get("note") or "") or None, None, None
    raw_note = live.get("note")
    note = raw_note if fresh_status and isinstance(raw_note, str) and raw_note else None
    return "idle", note, None, None


async def snapshot(s: AsyncSession) -> BgStatus:
    """Compute live progress and GPU status for Settings -> Тексты и перевод."""
    cfg = get_settings()
    configured = ai_llm.lyrics_configured(cfg)
    base_url, _, model, _ = ai_llm.lyrics_config(cfg)
    local = bool(base_url) and ai_llm.is_local(base_url)
    target = cfg.lyrics_translate_target if cfg.lyrics_translate_target in translate.LANGS else "ru"
    enabled = await is_enabled(s) if configured else False
    now = utcnow()

    fresh = outdated = untranslated = 0
    rate_per_hour: float | None = None
    eta_minutes: int | None = None
    last_at: datetime | None = None

    if configured:
        fresh_exists = exists(
            select(LyricsTranslation.track_id).where(
                LyricsTranslation.track_id == Lyrics.track_id,
                _fresh_filter(target, model),
                _line_count_matches(LyricsTranslation),
            )
        )
        any_exists = exists(
            select(LyricsTranslation.track_id).where(
                LyricsTranslation.track_id == Lyrics.track_id,
                LyricsTranslation.lang == target,
            )
        )
        fresh = int(
            await s.scalar(select(func.count(Lyrics.track_id)).where(Lyrics.kind != "none", fresh_exists)) or 0
        )
        outdated = int(
            await s.scalar(
                select(func.count(Lyrics.track_id)).where(Lyrics.kind != "none", any_exists, not_(fresh_exists))
            )
            or 0
        )
        untranslated = int(
            await s.scalar(
                select(func.count(Lyrics.track_id)).where(_foreign_sql_filter(target), not_(any_exists))
            )
            or 0
        )

        window_start = now - timedelta(minutes=60)
        recent_row = (
            await s.execute(
                select(
                    func.count(LyricsTranslation.track_id),
                    func.min(LyricsTranslation.updated_at),
                    func.max(LyricsTranslation.updated_at),
                ).where(
                    _fresh_filter(target, model),
                    LyricsTranslation.updated_at >= window_start,
                )
            )
        ).one()
        recent_cnt = int(recent_row[0] or 0)
        recent_min: datetime | None = recent_row[1]
        recent_max: datetime | None = recent_row[2]
        last_at = await s.scalar(select(func.max(LyricsTranslation.updated_at)).where(_fresh_filter(target, model)))
        if recent_cnt >= 2 and recent_min is not None and recent_max is not None:
            span_s = max((now - recent_min).total_seconds(), (recent_max - recent_min).total_seconds(), 120.0)
            rate = recent_cnt * 3600.0 / span_s
            rate_per_hour = round(rate, 1)
            remaining = outdated + untranslated
            if remaining > 0 and rate > 0.1:
                eta_minutes = max(1, round((remaining / rate) * 60.0))

    total = fresh + outdated + untranslated
    live_row = await s.get(AppSetting, BG_LIVE_KEY)
    live = dict(live_row.value_json) if live_row is not None and isinstance(live_row.value_json, dict) else {}
    state, note, current_artist, current_title = _resolve_live_state(
        configured=configured,
        enabled=enabled,
        total=total,
        outdated=outdated,
        untranslated=untranslated,
        live=live,
        now=now,
    )
    return BgStatus(
        configured=configured,
        enabled=enabled,
        is_local=local,
        model=model if configured else "",
        target=target,
        state=state,
        note=note,
        current_artist=current_artist,
        current_title=current_title,
        fresh=fresh,
        outdated=outdated,
        untranslated=untranslated,
        total=total,
        rate_per_hour=rate_per_hour,
        eta_minutes=eta_minutes,
        last_at=last_at,
    )


async def loop() -> None:
    """Background loop slowly translating and upgrading library lyrics whenever the GPU is free."""
    global _wake_event, _bg_loaded
    _wake_event = asyncio.Event()
    background_policy.register_wake(wake)
    await _sleep_or_wake(30)
    last_pause_live: tuple[LiveState, str | None] | None = None
    while True:
        delay = 60
        try:
            cfg = get_settings()
            if not ai_llm.lyrics_configured(cfg):
                last_pause_live = None
                await _sleep_or_wake(300)
                continue
            base_url, _, model, _ = ai_llm.lyrics_config(cfg)
            target = cfg.lyrics_translate_target if cfg.lyrics_translate_target in translate.LANGS else "ru"

            async with session_scope() as s:
                enabled = await is_enabled(s)
            if not enabled:
                last_pause_live = None
                await set_live("paused_user")
                await _sleep_or_wake(60)
                continue

            pol = await background_policy.current()
            if not background_policy.is_active_now(pol):
                last_pause_live = None
                if ai_llm.is_local(base_url):
                    await _unload_if_ours(base_url, model, reason="outside background schedule window")
                await set_live("idle", note=background_policy.pause_note(pol))
                await _sleep_or_wake(min(300.0, background_policy.seconds_until_window(pol)))
                continue

            pause_state, note = await check_gpu_ready(base_url, model)
            if pause_state is not None:
                if (pause_state, note) != last_pause_live:
                    await set_live(pause_state, note=note)
                    last_pause_live = (pause_state, note)
                if target == "ru":
                    async with session_scope() as s:
                        amalgama_pick = await _pick_next(s, target, model, exclude_sigs=_amalgama_missed_sigs)
                    if amalgama_pick is not None:
                        hit = await try_amalgama_only(amalgama_pick[0], target)
                        await _sleep_or_wake(4 if hit else 15)
                        continue
                await _sleep_or_wake(60)
                continue
            last_pause_live = None

            async with session_scope() as s:
                picked = await _pick_next(s, target, model)
            if picked is None:
                if ai_llm.is_local(base_url):
                    await _unload_if_ours(base_url, model, reason="all translations up to date")
                await set_live("done")
                await _sleep_or_wake(600)
                continue

            track_id, is_upgrade = picked
            try:
                if ai_llm.is_local(base_url):
                    _bg_loaded = True
                ok = await translate_one(track_id, target, is_upgrade=is_upgrade)
                delay = (20 if activity.listening() else 8) if ok else 15
            except translate.TranslateError as e:
                log.info("bg_translate: track %s failed (%s), cooling down", track_id, e)
                _failed_until[(track_id, target)] = utcnow() + timedelta(hours=6)
                await set_live("idle", note=str(e))
                delay = 30
        except asyncio.CancelledError:
            raise
        except (OSError, RuntimeError, ValueError, SQLAlchemyError):
            log.exception("bg_translate loop failed")
            last_pause_live = None
            await set_live("idle")
            delay = 120
        await _sleep_or_wake(delay)
