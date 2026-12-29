"""Lightweight 24/7 Amalgama-Lab collector, startup legacy purge, and translation status snapshot."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import CursorResult, and_, case, delete, exists, func, not_, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import activity, relay
from app.ai import llm as ai_llm
from app.config import get_settings
from app.db import session_scope
from app.events import bus
from app.lyrics import human_translate, translate, translations
from app.models.base import utcnow
from app.models.enrichment import SongFactsCache
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsTranslation
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import PlayEvent
from app.models.system import AppSetting

log = logging.getLogger(__name__)

BG_CFG_KEY = "lyrics_translate_bg"
BG_LIVE_KEY = "lyrics_translate_live"
DEAD_SETTINGS_KEY = "lyrics_translate"
EVENT = "lyrics_translate"

LiveState = Literal["working", "paused_user", "done", "idle", "off"]

_PROBED_MAX = 50_000
_PROBED_RESET_EVERY_S = 6 * 3600

_skip_sigs: set[tuple[int, str, str]] = set()
_amalgama_missed_sigs: set[tuple[int, str, str]] = set()
_probed_track_ids: set[int] = set()
_probed_reset_at = time.monotonic()
_wake_event: asyncio.Event | None = None


def _record_probed(track_id: int) -> None:
    if len(_probed_track_ids) >= _PROBED_MAX:
        _probed_track_ids.clear()
        _amalgama_missed_sigs.clear()
        _skip_sigs.clear()
    _probed_track_ids.add(track_id)


def wake() -> None:
    if _wake_event is not None:
        _wake_event.set()


def request_wake() -> None:
    """Wake the background Amalgama-Lab collector (locally and in the worker process)."""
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
    cloud_configured: bool
    model: str
    target: str
    state: LiveState
    note: str | None
    current_artist: str | None
    current_title: str | None
    fresh: int
    human_amalgama: int
    human_genius: int
    helium: int
    cloud: int
    untranslated: int
    total: int
    rate_per_hour: float | None
    eta_minutes: int | None
    last_at: datetime | None


def _default_enabled() -> bool:
    return True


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


async def purge_legacy_translations(s: AsyncSession) -> dict[str, int]:
    """Idempotently remove legacy/local translations, Gemma/Ollama facts translations, and dead settings."""
    bad_provider = or_(
        LyricsTranslation.provider.is_(None),
        LyricsTranslation.provider.not_in(("amalgama", "genius", "llm", "llm_human")),
    )
    bad_llm = and_(
        LyricsTranslation.provider.in_(("llm", "llm_human")),
        or_(
            func.coalesce(LyricsTranslation.prompt_ver, 0) < translate.PROMPT_VERSION,
            LyricsTranslation.model.is_(None),
            func.btrim(LyricsTranslation.model) == "",
            func.lower(LyricsTranslation.model).like("%gemma%"),
            func.lower(LyricsTranslation.model).like("%ollama%"),
        ),
    )
    res_tr = await s.execute(delete(LyricsTranslation).where(or_(bad_provider, bad_llm)))
    res_facts = await s.execute(
        update(SongFactsCache)
        .where(
            SongFactsCache.translated_model.is_not(None),
            or_(
                func.lower(SongFactsCache.translated_model).like("%gemma%"),
                func.lower(SongFactsCache.translated_model).like("%ollama%"),
            ),
        )
        .values(ru_json=None, translated_model=None)
    )
    res_cfg = await s.execute(delete(AppSetting).where(AppSetting.key == DEAD_SETTINGS_KEY))
    stale_live = 0
    live_row = await s.get(AppSetting, BG_LIVE_KEY)
    if live_row is not None and isinstance(live_row.value_json, dict):
        note = str(live_row.value_json.get("note") or "")
        state = str(live_row.value_json.get("state") or "")
        if note.startswith("Тихий режим") or state in ("waiting_embedder", "paused_gpu", "waiting_model"):
            await s.delete(live_row)
            stale_live = 1
    tr_count = res_tr.rowcount if isinstance(res_tr, CursorResult) else 0
    facts_count = res_facts.rowcount if isinstance(res_facts, CursorResult) else 0
    cfg_count = res_cfg.rowcount if isinstance(res_cfg, CursorResult) else 0
    return {
        "lyrics_translations": max(0, int(tr_count or 0)),
        "song_facts": max(0, int(facts_count or 0)),
        "settings": max(0, int(cfg_count or 0)) + stale_live,
    }


def _clean_filter(target: str, tbl: type[LyricsTranslation] = LyricsTranslation):
    return and_(
        tbl.lang == target,
        or_(
            tbl.provider.in_(("amalgama", "genius")),
            and_(
                tbl.provider.in_(("llm", "llm_human")),
                func.coalesce(tbl.prompt_ver, 0) >= translate.PROMPT_VERSION,
                tbl.model.is_not(None),
                func.btrim(tbl.model) != "",
                not_(func.lower(tbl.model).like("%gemma%")),
                not_(func.lower(tbl.model).like("%ollama%")),
            ),
        ),
    )


def _line_count_matches(tbl: type[LyricsTranslation] = LyricsTranslation):
    """Match translation line count against active `Lyrics` shape to ignore orphaned rows."""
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
        body = func.coalesce(Lyrics.search_text, "")
        cyr = func.length(func.regexp_replace(body, "[^а-яА-ЯёЁ]", "", "g"))
        uk = func.length(func.regexp_replace(body, "[^іїєґІЇЄҐ]", "", "g"))
        alpha = func.length(func.regexp_replace(body, "[^[:alpha:]]", "", "g"))
        return and_(base, alpha > 0, or_(cyr * 10 < alpha * 6, uk >= 3))
    return base


async def _check_candidate(
    s: AsyncSession,
    tid: int,
    target: str,
    exclude_sigs: set[tuple[int, str, str]] | None,
) -> tuple[int, str, str] | None:
    lyr = await s.get(Lyrics, tid)
    track = await s.get(Track, tid)
    if lyr is None or track is None:
        return None
    lines = translations.source_lines(lyr)
    body = "\n".join(lines)
    sig = translations.sig_of(lines)
    if not any(ch.isalpha() for ch in body) or translate.detect(body) == target:
        _skip_sigs.add((tid, target, sig))
        _record_probed(tid)
        return None
    if (tid, target, sig) in _skip_sigs:
        _record_probed(tid)
        return None
    if exclude_sigs is not None and (tid, target, sig) in exclude_sigs:
        _record_probed(tid)
        return None
    exact = await s.get(LyricsTranslation, (tid, target, sig))
    if exact is not None and translations.is_clean_translation(exact):
        _record_probed(tid)
        return None
    return tid, track.artist, track.title


async def _pick_next(
    s: AsyncSession,
    target: str,
    *,
    exclude_sigs: set[tuple[int, str, str]] | None = None,
) -> tuple[int, str, str] | None:
    """Pick highest-priority foreign track lacking a clean translation: liked → playlists → plays → library."""
    liked_sq = (
        select(PlaylistItem.track_id)
        .join(Playlist, Playlist.id == PlaylistItem.playlist_id)
        .where(Playlist.kind == "liked")
        .distinct()
        .subquery()
    )
    pl_sq = (
        select(PlaylistItem.track_id)
        .join(Playlist, Playlist.id == PlaylistItem.playlist_id)
        .where(Playlist.kind == "user")
        .distinct()
        .subquery()
    )
    pe_sq = (
        select(PlayEvent.track_id, func.max(PlayEvent.ts).label("last_ts"))
        .where(PlayEvent.track_id.is_not(None), PlayEvent.kind.in_(("like", "finish", "start")))
        .group_by(PlayEvent.track_id)
        .subquery()
    )
    has_clean_matching = exists(
        select(LyricsTranslation.track_id).where(
            LyricsTranslation.track_id == Lyrics.track_id,
            _clean_filter(target),
            _line_count_matches(LyricsTranslation),
        )
    )
    priority = case(
        (liked_sq.c.track_id.is_not(None), 0),
        (pl_sq.c.track_id.is_not(None), 1),
        (pe_sq.c.track_id.is_not(None), 2),
        else_=3,
    )
    conds = [_foreign_sql_filter(target), not_(has_clean_matching)]
    if _probed_track_ids:
        conds.append(Lyrics.track_id.not_in(_probed_track_ids))
    rows = (
        await s.scalars(
            select(Lyrics.track_id)
            .outerjoin(liked_sq, liked_sq.c.track_id == Lyrics.track_id)
            .outerjoin(pl_sq, pl_sq.c.track_id == Lyrics.track_id)
            .outerjoin(pe_sq, pe_sq.c.track_id == Lyrics.track_id)
            .where(*conds)
            .order_by(priority, pe_sq.c.last_ts.desc().nulls_last(), Lyrics.track_id.desc())
            .limit(120)
        )
    ).all()
    for tid in rows:
        picked = await _check_candidate(s, int(tid), target, exclude_sigs)
        if picked is not None:
            return picked
    return None


async def try_amalgama_only(track_id: int, target: str) -> bool:
    """Zero-LLM, zero-GPU Amalgama-Lab lookup saving exact human translations 24/7."""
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
        _record_probed(track_id)
        return False
    aligned, provider, model_tag = hit
    async with session_scope() as s:
        await translations.save_human_exact(s, track_id, target, lines, aligned, provider, model_tag)
    return True


def _resolve_live_state(
    *,
    enabled: bool,
    total: int,
    untranslated: int,
    live: dict[str, object],
    now: datetime,
) -> tuple[LiveState, str | None, str | None, str | None]:
    if not enabled:
        return "paused_user", "Фоновый сбор Amalgama-Lab на паузе — переводы по кнопке в плеере работают как обычно", None, None
    if total > 0 and untranslated == 0:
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
    raw_note = live.get("note")
    note = raw_note if fresh_status and isinstance(raw_note, str) and raw_note else None
    return "idle", note, None, None


async def _bucket_counts(s: AsyncSession, target: str) -> tuple[int, int, int, int, int]:
    """Count clean translated tracks split into mutually exclusive source buckets."""
    rn = func.row_number().over(
        partition_by=LyricsTranslation.track_id,
        order_by=(
            case((LyricsTranslation.provider.in_(("amalgama", "genius")), 0), else_=1),
            LyricsTranslation.updated_at.desc(),
        ),
    ).label("rn")
    ranked = (
        select(
            LyricsTranslation.provider.label("provider"),
            func.coalesce(LyricsTranslation.model, "").label("model"),
            rn,
        )
        .join(Lyrics, Lyrics.track_id == LyricsTranslation.track_id)
        .where(Lyrics.kind != "none", _clean_filter(target), _line_count_matches(LyricsTranslation))
        .subquery()
    )
    is_amalgama = or_(
        ranked.c.provider == "amalgama",
        and_(ranked.c.provider == "llm_human", ranked.c.model.like("amalgama+%")),
    )
    is_genius = or_(
        ranked.c.provider == "genius",
        and_(ranked.c.provider == "llm_human", ranked.c.model.like("genius+%")),
    )
    is_helium = and_(ranked.c.provider == "llm", func.lower(ranked.c.model).like("%helium%"))
    is_cloud = and_(not_(is_amalgama), not_(is_genius), not_(is_helium))
    row = (
        await s.execute(
            select(
                func.count(),
                func.count().filter(is_amalgama),
                func.count().filter(is_genius),
                func.count().filter(is_helium),
                func.count().filter(is_cloud),
            ).where(ranked.c.rn == 1)
        )
    ).one()
    return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0), int(row[3] or 0), int(row[4] or 0)


async def snapshot(s: AsyncSession) -> BgStatus:
    """Compute clean translation breakdown and live Amalgama-Lab collector status."""
    cfg = get_settings()
    cloud_ok = ai_llm.cloud_configured(cfg)
    target = cfg.lyrics_translate_target if cfg.lyrics_translate_target in translate.LANGS else "ru"
    enabled = await is_enabled(s)
    now = utcnow()

    fresh, human_amalgama, human_genius, helium, cloud = await _bucket_counts(s, target)
    clean_exists = exists(
        select(LyricsTranslation.track_id).where(
            LyricsTranslation.track_id == Lyrics.track_id,
            _clean_filter(target),
            _line_count_matches(LyricsTranslation),
        )
    )
    untranslated = int(
        await s.scalar(select(func.count(Lyrics.track_id)).where(_foreign_sql_filter(target), not_(clean_exists))) or 0
    )

    window_start = now - timedelta(minutes=60)
    recent_row = (
        await s.execute(
            select(
                func.count(func.distinct(LyricsTranslation.track_id)),
                func.min(LyricsTranslation.updated_at),
                func.max(LyricsTranslation.updated_at),
            ).where(_clean_filter(target), LyricsTranslation.updated_at >= window_start)
        )
    ).one()
    recent_cnt = int(recent_row[0] or 0)
    recent_min: datetime | None = recent_row[1]
    recent_max: datetime | None = recent_row[2]
    last_at = await s.scalar(select(func.max(LyricsTranslation.updated_at)).where(_clean_filter(target)))
    rate_per_hour: float | None = None
    eta_minutes: int | None = None
    if recent_cnt >= 2 and recent_min is not None and recent_max is not None:
        span_s = max((now - recent_min).total_seconds(), (recent_max - recent_min).total_seconds(), 120.0)
        rate = recent_cnt * 3600.0 / span_s
        rate_per_hour = round(rate, 1)
        if untranslated > 0 and rate > 0.1:
            eta_minutes = max(1, round((untranslated / rate) * 60.0))

    total = fresh + untranslated
    live_row = await s.get(AppSetting, BG_LIVE_KEY)
    live = dict(live_row.value_json) if live_row is not None and isinstance(live_row.value_json, dict) else {}
    state, note, current_artist, current_title = _resolve_live_state(
        enabled=enabled,
        total=total,
        untranslated=untranslated,
        live=live,
        now=now,
    )
    return BgStatus(
        configured=True,
        enabled=enabled,
        cloud_configured=cloud_ok,
        model=cfg.llm_model.strip() if cloud_ok else "",
        target=target,
        state=state,
        note=note,
        current_artist=current_artist,
        current_title=current_title,
        fresh=fresh,
        human_amalgama=human_amalgama,
        human_genius=human_genius,
        helium=helium,
        cloud=cloud,
        untranslated=untranslated,
        total=total,
        rate_per_hour=rate_per_hour,
        eta_minutes=eta_minutes,
        last_at=last_at,
    )


async def loop() -> None:
    """24/7 zero-GPU Amalgama-Lab collector with one-time startup purge of legacy/local translations."""
    global _wake_event, _probed_reset_at
    _wake_event = asyncio.Event()
    _probed_reset_at = time.monotonic()
    try:
        async with session_scope() as s:
            purged = await purge_legacy_translations(s)
        if any(purged.values()):
            log.info("bg_translate: purged legacy translations %s", purged)
    except (SQLAlchemyError, OSError):
        log.exception("bg_translate: startup legacy purge failed")

    await _sleep_or_wake(30)
    while True:
        delay = 60
        try:
            cfg = get_settings()
            target = cfg.lyrics_translate_target if cfg.lyrics_translate_target in translate.LANGS else "ru"
            async with session_scope() as s:
                enabled = await is_enabled(s)
            if not enabled:
                await set_live("paused_user")
                await _sleep_or_wake(60)
                continue
            if target != "ru":
                await set_live("idle", note="Фоновый сбор Amalgama-Lab доступен для русского языка")
                await _sleep_or_wake(300)
                continue

            if _probed_track_ids and time.monotonic() - _probed_reset_at >= _PROBED_RESET_EVERY_S:
                _probed_track_ids.clear()
                _amalgama_missed_sigs.clear()
                _skip_sigs.clear()
                _probed_reset_at = time.monotonic()

            async with session_scope() as s:
                picked = await _pick_next(s, target, exclude_sigs=_amalgama_missed_sigs)
                untranslated_left = 0
                if picked is None:
                    clean_exists = exists(
                        select(LyricsTranslation.track_id).where(
                            LyricsTranslation.track_id == Lyrics.track_id,
                            _clean_filter(target),
                            _line_count_matches(LyricsTranslation),
                        )
                    )
                    untranslated_left = int(
                        await s.scalar(
                            select(func.count(Lyrics.track_id)).where(_foreign_sql_filter(target), not_(clean_exists))
                        )
                        or 0
                    )
            if picked is None:
                if untranslated_left == 0:
                    await set_live("done")
                else:
                    await set_live("idle", note="Все треки проверены на Amalgama-Lab — остальные ждут Helium или облачный ИИ")
                await _sleep_or_wake(600)
                continue

            track_id, artist, title = picked
            await set_live("working", artist=artist, title=title)
            await try_amalgama_only(track_id, target)
            delay = 25 if activity.listening() else 12
        except asyncio.CancelledError:
            raise
        except (OSError, RuntimeError, ValueError, SQLAlchemyError):
            log.exception("bg_translate loop failed")
            await set_live("idle")
            delay = 120
        await _sleep_or_wake(delay)
