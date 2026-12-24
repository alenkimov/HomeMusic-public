"""Shadow «Before / After» audition stand for the decoupled lyrics & vocal karaoke engine."""

from __future__ import annotations

import asyncio
import logging
import statistics
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, vocal
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.library import cards
from app.library.files import main_of
from app.library.layout import library_abs
from app.library.schemas import NdSongOut
from app.lyrics import archive, clean, judge, parse, service, similarity, translate
from app.lyrics import vocal_math as vocal_match
from app.lyrics.providers import TITLES
from app.mixes import embedder
from app.models.base import utcnow
from app.models.library import Track, TrackAudioAnalysis, TrackFile
from app.models.lyrics import LyricLabItem, Lyrics, LyricsKind, LyricsSourceRead, LyricsVariant

log = logging.getLogger(__name__)

LabBucket = Literal["locked_synced", "timing_conflict", "wrong_lyrics", "edge_ads", "custom"]
LabVerdict = Literal["good", "bad"]

BUCKET_TITLES: dict[str, str] = {
    "locked_synced": "Построчный → Пословный",
    "timing_conflict": "Конфликт таймингов",
    "wrong_lyrics": "Чужой текст",
    "edge_ads": "Реклама на краях",
    "custom": "Выбран вручную",
}

FAST_LAB_SOURCES: tuple[str, ...] = (
    "lrcred",
    "lyricsplus",
    "karalyr",
    "lrclib",
    "yandex",
    "spotify",
    "netease",
    "genius",
)

_run_task: asyncio.Task[None] | None = None
_current_track_id: int | None = None


@dataclass(frozen=True)
class LabSearchHit:
    track_id: int
    artist: str
    title: str
    album: str | None
    kind: LyricsKind
    in_lab: bool


@dataclass(frozen=True)
class LabStats:
    total_filed: int
    word_count: int
    synced_count: int
    plain_count: int
    none_count: int
    locked_synced_count: int


@dataclass(frozen=True)
class LabRowView:
    item: LyricLabItem
    card: NdSongOut
    applied: bool


@dataclass(frozen=True)
class LabOverview:
    auto_v2: bool
    running: bool
    current_track_id: int | None
    queued_count: int
    ready_count: int
    good_count: int
    bad_count: int
    stats: LabStats
    items: list[LabRowView]


def source_label(src: str | None) -> str:
    if not src:
        return "—"
    if src in ("mms_fa", "aligned"):
        return "ИИ MMS_FA"
    if src == "whisper":
        return "Распознано по аудио"
    if src == archive.MANUAL_SOURCE:
        return "Вручную"
    if src == archive.HUB_SOURCE:
        return "Эталон Хаба"
    return TITLES.get(src, src)


def _artist_key(artist: str) -> str:
    return artist.split(",")[0].strip().casefold()


def _variant_conflict_ms(variants: list[LyricsVariant]) -> int:
    """Estimate maximum timing disagreement (ms) between pairs of timed variants on the same track."""
    best_conflict = 0
    timed = [v for v in variants if isinstance(v.lines_json, list) and len(v.lines_json) >= 5]
    for idx in range(len(timed)):
        la = timed[idx].lines_json or []
        ta = [
            (str(x.get("text") or "").strip().casefold(), int(x["t"]))
            for x in la
            if isinstance(x, dict) and isinstance(x.get("t"), (int, float)) and str(x.get("text") or "").strip()
        ]
        if len(ta) < 5:
            continue
        map_a: dict[str, int] = {}
        for txt, t_ms in ta:
            if len(txt) >= 6 and txt not in map_a:
                map_a[txt] = t_ms
        for jdx in range(idx + 1, len(timed)):
            lb = timed[jdx].lines_json or []
            deltas: list[int] = []
            for x in lb:
                if not isinstance(x, dict) or not isinstance(x.get("t"), (int, float)):
                    continue
                txt = str(x.get("text") or "").strip().casefold()
                if txt in map_a:
                    deltas.append(int(x["t"]) - map_a[txt])
            if len(deltas) < 4:
                continue
            ds = sorted(deltas)
            med = abs(round(statistics.median(ds)))
            iqr = int(ds[(3 * len(ds)) // 4] - ds[len(ds) // 4])
            best_conflict = max(best_conflict, med, iqr * 2)
    return best_conflict


async def select_lab_candidates(s: AsyncSession, *, per_bucket: int = 10) -> list[tuple[int, LabBucket]]:
    """Pick up to `4 * per_bucket` real library tracks across the 4 diagnostic buckets with artist diversity."""
    chosen: list[tuple[int, LabBucket]] = []
    used_ids: set[int] = set()

    def take_diverse(candidates: list[tuple[int, str]], bucket: LabBucket) -> None:
        per_artist: dict[str, int] = {}
        count = 0
        for tid, artist in candidates:
            if count >= per_bucket or tid in used_ids:
                continue
            akey = _artist_key(artist)
            if per_artist.get(akey, 0) >= 2:
                continue
            per_artist[akey] = per_artist.get(akey, 0) + 1
            used_ids.add(tid)
            chosen.append((tid, bucket))
            count += 1

    # 1. Locked line-synced tracks ready for GPU MMS_FA word karaoke
    locked_rows = (await s.execute(
        select(Track.id, Track.artist)
        .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .join(Lyrics, Lyrics.track_id == Track.id)
        .join(TrackAudioAnalysis, TrackAudioAnalysis.file_uid == TrackFile.uid)
        .where(
            Lyrics.kind == "synced",
            TrackAudioAnalysis.lyrics_match_ratio >= 0.65,
            TrackAudioAnalysis.aligner_ver < vocal.CURRENT_ALIGNER_VER,
        )
        .order_by(TrackAudioAnalysis.lyrics_match_ratio.desc(), Track.id.desc())
        .limit(per_bucket * 8)
    )).all()
    take_diverse([(int(tid), str(art)) for tid, art in locked_rows], "locked_synced")

    # 2. Multi-source tracks with diverging timestamps on identical words
    multi_tids = list((await s.scalars(
        select(LyricsVariant.track_id)
        .join(TrackFile, (TrackFile.track_id == LyricsVariant.track_id) & TrackFile.main.is_(True))
        .where(LyricsVariant.kind.in_(("word", "synced")), LyricsVariant.source != "whisper")
        .group_by(LyricsVariant.track_id)
        .having(func.count(LyricsVariant.id) >= 2)
        .order_by(func.count(LyricsVariant.id).desc())
        .limit(180)
    )).all())
    if multi_tids:
        v_rows = list((await s.scalars(
            select(LyricsVariant).where(
                LyricsVariant.track_id.in_(multi_tids),
                LyricsVariant.kind.in_(("word", "synced")),
                LyricsVariant.source != "whisper",
            )
        )).all())
        by_tid: dict[int, list[LyricsVariant]] = {}
        for v in v_rows:
            by_tid.setdefault(v.track_id, []).append(v)
        scored_conflicts: list[tuple[int, int]] = []
        for tid, vlist in by_tid.items():
            cms = _variant_conflict_ms(vlist)
            if cms >= 700:
                scored_conflicts.append((cms, tid))
        scored_conflicts.sort(reverse=True)
        top_conflict_ids = [tid for _, tid in scored_conflicts[: per_bucket * 6]]
        if top_conflict_ids:
            artists_map = dict((await s.execute(
                select(Track.id, Track.artist).where(Track.id.in_(top_conflict_ids))
            )).all())
            take_diverse(
                [(tid, str(artists_map.get(tid, ""))) for tid in top_conflict_ids if tid in artists_map],
                "timing_conflict",
            )

    # 3. Active lyrics mismatching the singer's voice on real full-length vocal songs
    wrong_rows = (await s.execute(
        select(Track.id, Track.artist)
        .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .join(Lyrics, Lyrics.track_id == Track.id)
        .join(TrackAudioAnalysis, TrackAudioAnalysis.file_uid == TrackFile.uid)
        .where(
            Lyrics.kind != "none",
            Track.duration_s >= 60,
            TrackAudioAnalysis.vocal_ratio >= 0.16,
            TrackAudioAnalysis.lyrics_match_ratio.is_not(None),
            TrackAudioAnalysis.lyrics_match_ratio < 0.25,
            func.jsonb_array_length(TrackAudioAnalysis.transcript_json) >= 4,
        )
        .order_by(TrackAudioAnalysis.vocal_ratio.desc(), Track.id.desc())
        .limit(per_bucket * 8)
    )).all()
    take_diverse([(int(tid), str(art)) for tid, art in wrong_rows], "wrong_lyrics")

    # 4. Active lyrics polluted with watermarks, URLs, or edge credits/promos
    ad_scan_rows = (await s.execute(
        select(Track.id, Track.artist, Lyrics.lines_json, Lyrics.plain)
        .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .join(Lyrics, Lyrics.track_id == Track.id)
        .where(Lyrics.kind != "none")
        .order_by(Track.id.desc())
        .limit(2500)
    )).all()
    ad_candidates: list[tuple[int, str]] = []
    for tid, art, ljson, lplain in ad_scan_rows:
        lines = (
            [str(x.get("text") or "") for x in ljson if isinstance(x, dict)]
            if isinstance(ljson, list) and ljson
            else (str(lplain or "")).splitlines()
        )
        if clean.find_junk_indices(lines):
            ad_candidates.append((int(tid), str(art)))
            if len(ad_candidates) >= per_bucket * 6:
                break
    take_diverse(ad_candidates, "edge_ads")

    return chosen


def _compute_before_metrics(
    lyr: Lyrics | None,
    analysis: TrackAudioAnalysis | None,
) -> tuple[float | None, int | None]:
    if lyr is None or lyr.kind == "none" or analysis is None:
        return None, None
    whisper_words, whisper_lines, vocal_ratio = judge.extract_whisper_words(analysis)
    cleaned_w = vocal_match.strip_whisper_hallucinations(whisper_lines) if whisper_lines else []
    usable = bool(
        whisper_lines
        and (vocal_ratio is None or vocal_ratio >= 0.08)
        and vocal_match.is_whisper_usable(whisper_lines, cleaned=cleaned_w)
    )
    raw_lines: list[str] = (
        [str(x.get("text") or "") for x in lyr.lines_json if isinstance(x, dict)]
        if isinstance(lyr.lines_json, list) and lyr.lines_json
        else [str(s) for s in (lyr.plain or "").splitlines()]
    )
    vmatch: float | None = None
    if usable and raw_lines:
        vmatch, _ = vocal_match.vocal_lyrics_similarity(raw_lines, whisper_lines, cleaned_w=cleaned_w)
    timed_json = [x for x in lyr.lines_json if isinstance(x, dict)] if isinstance(lyr.lines_json, list) else None
    t_metrics = judge.evaluate_timing_against_whisper(timed_json, whisper_words) if timed_json else None
    return vmatch, (t_metrics.drift_iqr_ms if t_metrics else None)


def _summarize_diff(item: LyricLabItem, sel: judge.JudgedSelection) -> str:
    parts: list[str] = []
    if item.before_kind != sel.kind:
        kind_ru = {"word": "пословное караоке", "synced": "построчный тайминг", "plain": "текст без таймингов", "none": "нет текста"}
        parts.append(f"{kind_ru.get(item.before_kind, item.before_kind)} → {kind_ru.get(sel.kind, sel.kind)}")
    elif sel.timing and item.before_source != sel.source:
        parts.append(f"тайминг: {source_label(item.before_source)} → {source_label(sel.timing.source)}")

    if (
        item.before_vocal_match is not None
        and sel.vocal_match is not None
        and sel.vocal_match - item.before_vocal_match >= 0.15
    ):
        parts.append(f"совпадение с голосом {round(item.before_vocal_match * 100)}% → {round(sel.vocal_match * 100)}%")
    elif sel.vocal_match is not None:
        parts.append(f"голос {round(sel.vocal_match * 100)}%")

    if (
        item.before_drift_iqr_ms is not None
        and sel.drift_iqr_ms is not None
        and item.before_drift_iqr_ms - sel.drift_iqr_ms >= 250
    ):
        parts.append(f"разброс ±{item.before_drift_iqr_ms} → ±{sel.drift_iqr_ms} мс")
    elif sel.drift_iqr_ms is not None:
        parts.append(f"разброс ±{sel.drift_iqr_ms} мс")

    if sel.stripped_ads:
        parts.append(f"срезано мусора: {len(sel.stripped_ads)}")

    return " · ".join(parts) if parts else sel.reason


async def process_lab_track(track_id: int, *, probe_missing: bool = True) -> None:
    """Run shadow multi-source probe, Vocal Judge, and (when needed) GPU MMS_FA word alignment for one Stand track."""
    async with session_scope() as s:
        track = await s.get(Track, track_id)
        item = await s.get(LyricLabItem, track_id)
        if track is None or item is None:
            return
        main_file = await main_of(s, track_id)
        file_uid = main_file.uid if main_file else None
        file_path = main_file.path if main_file else None
        analysis = await s.get(TrackAudioAnalysis, file_uid) if file_uid else None
        lyr = await s.get(Lyrics, track_id)

        if item.before_lines_json is None and item.before_plain is None and lyr is not None:
            vmatch, diqr = _compute_before_metrics(lyr, analysis)
            item.before_kind = lyr.kind
            item.before_source = lyr.source
            item.before_offset_ms = lyr.offset_ms
            item.before_vocal_match = vmatch
            item.before_drift_iqr_ms = diqr
            item.before_lines_json = [x for x in lyr.lines_json if isinstance(x, dict)] if isinstance(lyr.lines_json, list) else None
            item.before_plain = lyr.plain
        item.status = "running"
        item.updated_at = utcnow()

        query = await service.query_of(s, track)
        settings = await service.get_settings_row(s)
        enabled_set = set(service.enabled(settings))
        existing_reads = {
            r.source: r
            for r in (await s.scalars(select(LyricsSourceRead).where(LyricsSourceRead.track_id == track_id))).all()
        }
        to_probe: list[tuple[str, str]] = []
        if probe_missing:
            for src in FAST_LAB_SOURCES:
                if src not in enabled_set:
                    continue
                skey = await service.source_key(s, track, query, src)
                if not service.fresh(existing_reads.get(src), skey):
                    to_probe.append((src, skey))

        cat = track.catalog if isinstance(track.catalog, dict) else {}
        cat_dur = cat.get("duration_s")
        expected_ms = round(float(cat_dur) * 1000) if isinstance(cat_dur, (int, float)) and cat_dur > 0 else None

    if to_probe:
        for start_idx in range(0, len(to_probe), 3):
            chunk = to_probe[start_idx : start_idx + 3]
            started = utcnow()
            results = await asyncio.gather(*(service.probe(query, src) for src, _ in chunk))
            async with session_scope() as s:
                for (src, skey), (status, found, _) in zip(chunk, results, strict=True):
                    saved = await s.get(LyricsSourceRead, (track_id, src))
                    await service.record_source(s, track_id, src, skey, status, found, started, saved)
            await asyncio.sleep(0.15)

    need_gpu = False
    align_lines: list[str] = []
    lang_hint: str | None = None
    async with session_scope() as s:
        sel = await judge.judge_track(s, track_id, file_uid=file_uid, respect_text_pin=False)
        if sel.needs_gpu_mms_fa and sel.text is not None and file_path and embedder.configured():
            if await asyncio.to_thread(library_abs(file_path).is_file):
                need_gpu = True
                align_lines = list(sel.text.lines_text)
                langs = translate.languages("\n".join(align_lines)) if align_lines else []
                lang_hint = langs[0] if len(langs) == 1 else None

    if need_gpu and file_path and file_uid and align_lines:
        try:
            async with embedder.EmbedderClient() as client:
                res = await client.analyze_vocal(
                    file_path,
                    lyrics_lines=align_lines,
                    language=lang_hint,
                    expected_duration_ms=expected_ms,
                )
            async with session_scope() as s:
                track = await s.get(Track, track_id)
                if track is not None:
                    now = utcnow()
                    raw_tr = vocal.words_to_lines(res.words)
                    tr_lines = [ln for ln in raw_tr if not vocal_match.is_hallucination_line(str(ln.get("text") or ""))]
                    stmt = insert(TrackAudioAnalysis).values(
                        file_uid=file_uid,
                        track_id=track_id,
                        vocal_ratio=float(res.vocal_ratio),
                        language=res.language,
                        transcript_json=tr_lines,
                        lyrics_match_ratio=float(res.match_ratio) if res.match_ratio is not None else None,
                        suggested_offset_ms=res.suggested_offset_ms,
                        censor_hits_json=[],
                        aligner_ver=vocal.CURRENT_ALIGNER_VER,
                        checked_at=now,
                    ).on_conflict_do_update(
                        index_elements=[TrackAudioAnalysis.file_uid],
                        set_={
                            "vocal_ratio": float(res.vocal_ratio),
                            "language": res.language,
                            "transcript_json": tr_lines,
                            "lyrics_match_ratio": float(res.match_ratio) if res.match_ratio is not None else None,
                            "suggested_offset_ms": res.suggested_offset_ms,
                            "aligner_ver": vocal.CURRENT_ALIGNER_VER,
                            "checked_at": now,
                        },
                    )
                    await s.execute(stmt)
                    full_len = vocal.matches_catalog_duration(track)
                    mratio = float(res.match_ratio) if res.match_ratio is not None else 0.0
                    if res.aligned_lines and mratio >= 0.45 and not (res.trimmed and full_len):
                        await archive.keep(
                            s,
                            track_id,
                            "aligned",
                            "word",
                            res.aligned_lines,
                            parse.plain_of(res.aligned_lines, "\n".join(align_lines)),
                            details={"match_ratio": round(mratio, 4), "forced": bool(res.forced_aligned), "lab": True},
                        )
        except (embedder.EmbedderDown, *EXTERNAL_ERRORS, OSError, RuntimeError, ValueError) as exc:
            log.warning("lyrics lab: GPU alignment skipped for track %s: %r", track_id, exc)

    async with session_scope() as s:
        item = await s.get(LyricLabItem, track_id)
        if item is None:
            return
        if item.before_vocal_match is None and file_uid:
            analysis = await s.get(TrackAudioAnalysis, file_uid)
            lyr = await s.get(Lyrics, track_id)
            vmatch, diqr = _compute_before_metrics(lyr, analysis)
            item.before_vocal_match = vmatch
            item.before_drift_iqr_ms = diqr

        sel = await judge.judge_track(s, track_id, file_uid=file_uid, respect_text_pin=False)
        item.status = "ready"
        item.after_text_id = sel.text.id if sel.text else None
        item.after_timing_id = sel.timing.id if sel.timing else None
        item.after_kind = sel.kind
        item.after_text_sources = [src for src in (sel.text.sources or []) if src != "aligned"] if sel.text else []
        item.after_timing_source = sel.timing.source if sel.timing else sel.source
        item.after_offset_ms = sel.offset_ms
        item.after_vocal_match = sel.vocal_match
        item.after_drift_iqr_ms = sel.drift_iqr_ms
        item.after_lines_json = sel.lines_json
        item.after_plain = None if sel.lines_json else sel.plain
        item.stripped_ads = sel.stripped_ads
        item.preview_ms = judge.pick_preview_ms(sel.lines_json or item.before_lines_json)
        item.summary = _summarize_diff(item, sel)
        item.updated_at = utcnow()


async def _runner_loop() -> None:
    global _current_track_id
    try:
        while True:
            async with session_scope() as s:
                next_tid = await s.scalar(
                    select(LyricLabItem.track_id)
                    .where(LyricLabItem.status.in_(("queued", "running")))
                    .order_by(
                        (LyricLabItem.bucket == "custom").desc(),
                        LyricLabItem.updated_at.asc(),
                        LyricLabItem.track_id.asc(),
                    )
                    .limit(1)
                )
            if next_tid is None:
                break
            _current_track_id = int(next_tid)
            try:
                await process_lab_track(int(next_tid))
            except (SQLAlchemyError, *EXTERNAL_ERRORS, RuntimeError, ValueError) as exc:
                log.exception("lyrics lab: track %s failed: %r", next_tid, exc)
                async with session_scope() as s:
                    failed_item = await s.get(LyricLabItem, int(next_tid))
                    if failed_item is not None:
                        failed_item.status = "error"
                        failed_item.summary = f"Ошибка проверки: {exc}"
                        failed_item.updated_at = utcnow()
            await asyncio.sleep(0.1)
    finally:
        _current_track_id = None


def ensure_runner_awake() -> bool:
    global _run_task
    if _run_task is not None and not _run_task.done():
        return True
    _run_task = asyncio.create_task(_runner_loop(), name="lyrics-lab-runner")
    return True


async def seed_and_start(s: AsyncSession, *, per_bucket: int = 10, reset: bool = False) -> int:
    """Populate the 40-track Stand across the 4 buckets and start the background audition runner."""
    if reset:
        existing = list((await s.scalars(select(LyricLabItem).where(LyricLabItem.bucket != "custom"))).all())
        for row in existing:
            await s.delete(row)
        await s.flush()

    have_ids = set((await s.scalars(select(LyricLabItem.track_id))).all())
    picked = await select_lab_candidates(s, per_bucket=per_bucket)
    added = 0
    now = utcnow()
    for tid, bucket in picked:
        if tid in have_ids:
            continue
        lyr = await s.get(Lyrics, tid)
        main_file = await main_of(s, tid)
        analysis = await s.get(TrackAudioAnalysis, main_file.uid) if main_file else None
        vmatch, diqr = _compute_before_metrics(lyr, analysis)
        s.add(LyricLabItem(
            track_id=tid,
            bucket=bucket,
            status="queued",
            before_kind=lyr.kind if lyr else "none",
            before_source=lyr.source if lyr else None,
            before_offset_ms=lyr.offset_ms if lyr else 0,
            before_vocal_match=vmatch,
            before_drift_iqr_ms=diqr,
            before_lines_json=(
                [x for x in lyr.lines_json if isinstance(x, dict)]
                if lyr and isinstance(lyr.lines_json, list)
                else None
            ),
            before_plain=lyr.plain if lyr else None,
            updated_at=now,
        ))
        added += 1
    if not added:
        ready_items = list((await s.scalars(select(LyricLabItem).where(LyricLabItem.status == "error"))).all())
        for row in ready_items:
            row.status = "queued"
            row.updated_at = now
            added += 1
    await s.flush()
    return added


async def enqueue_custom_track(s: AsyncSession, track_id: int) -> LyricLabItem:
    track = await s.get(Track, track_id)
    if track is None:
        raise LookupError("Трек не найден в медиатеке")
    item = await s.get(LyricLabItem, track_id)
    now = utcnow()
    if item is None:
        lyr = await s.get(Lyrics, track_id)
        main_file = await main_of(s, track_id)
        analysis = await s.get(TrackAudioAnalysis, main_file.uid) if main_file else None
        vmatch, diqr = _compute_before_metrics(lyr, analysis)
        item = LyricLabItem(
            track_id=track_id,
            bucket="custom",
            status="queued",
            before_kind=lyr.kind if lyr else "none",
            before_source=lyr.source if lyr else None,
            before_offset_ms=lyr.offset_ms if lyr else 0,
            before_vocal_match=vmatch,
            before_drift_iqr_ms=diqr,
            before_lines_json=(
                [x for x in lyr.lines_json if isinstance(x, dict)]
                if lyr and isinstance(lyr.lines_json, list)
                else None
            ),
            before_plain=lyr.plain if lyr else None,
            updated_at=now,
        )
        s.add(item)
    else:
        item.status = "queued"
        item.updated_at = now
    await s.flush()
    return item


async def search_library_tracks(s: AsyncSession, q: str, *, limit: int = 12) -> list[LabSearchHit]:
    needle = q.strip()
    if len(needle) < 2:
        return []
    pattern = f"%{needle}%"
    rows = (await s.execute(
        select(Track.id, Track.artist, Track.title, Track.album, Lyrics.kind, LyricLabItem.track_id)
        .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .outerjoin(Lyrics, Lyrics.track_id == Track.id)
        .outerjoin(LyricLabItem, LyricLabItem.track_id == Track.id)
        .where(or_(Track.artist.ilike(pattern), Track.title.ilike(pattern)))
        .order_by(Track.id.desc())
        .limit(min(max(limit, 1), 30))
    )).all()
    return [
        LabSearchHit(
            track_id=int(tid),
            artist=str(art),
            title=str(tit),
            album=str(alb) if alb else None,
            kind=lkind if lkind in ("word", "synced", "plain", "none") else "none",
            in_lab=lab_tid is not None,
        )
        for tid, art, tit, alb, lkind, lab_tid in rows
    ]


async def set_verdict(s: AsyncSession, track_id: int, verdict: LabVerdict | None) -> LyricLabItem:
    item = await s.get(LyricLabItem, track_id)
    if item is None:
        raise LookupError("Трек не найден на стенде")
    item.verdict = verdict
    item.updated_at = utcnow()
    await s.flush()
    return item


async def apply_item(s: AsyncSession, track_id: int) -> Lyrics:
    item = await s.get(LyricLabItem, track_id)
    if item is None or item.status != "ready":
        raise LookupError("Результат для этого трека ещё не готов")
    await service.ensure_row(s, track_id)
    row = await s.get_one(Lyrics, track_id, with_for_update=True, populate_existing=True)
    main_file = await main_of(s, track_id)
    was_kind = row.kind
    sel = await judge.judge_track(
        s,
        track_id,
        file_uid=main_file.uid if main_file else None,
        respect_text_pin=False,
    )
    variant = await judge.apply_selection_to_row(s, row, sel)
    if row.source != archive.MANUAL_SOURCE:
        row.pinned = False
    if item.verdict is None:
        item.verdict = "good"
    item.updated_at = utcnow()
    await s.flush()
    await similarity.sync_signatures(s, {track_id})
    audit.record(
        s,
        "track",
        track_id,
        category="lyrics",
        kind="lyrics.updated",
        diff={"lyrics_kind": [was_kind, row.kind]},
        meta={"source": row.source, "kind": row.kind, "from_lab": True},
        reason=item.summary or "Применён эталон со стенда проверки текстов",
        ref_type="lyrics_variant" if variant else None,
        ref_id=variant.id if variant else None,
    )
    return row


async def apply_batch(s: AsyncSession, *, include_unreviewed: bool = False) -> int:
    rows = list((await s.scalars(select(LyricLabItem).where(LyricLabItem.status == "ready"))).all())
    applied = 0
    for item in rows:
        if item.verdict == "bad":
            continue
        if not include_unreviewed and item.verdict != "good":
            continue
        await apply_item(s, item.track_id)
        applied += 1
    return applied


async def set_auto_v2(s: AsyncSession, enabled: bool) -> bool:
    saved = await service.save_settings(s, {"auto_v2": enabled})
    await s.flush()
    return bool(saved.get("auto_v2", False))


async def get_overview(s: AsyncSession) -> LabOverview:
    settings = await service.get_settings_row(s)
    auto_v2 = bool(settings.get("auto_v2", False))
    running = _run_task is not None and not _run_task.done()

    total_filed = int((await s.scalar(
        select(func.count(Track.id)).join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
    )) or 0)
    kind_counts = dict((await s.execute(
        select(Lyrics.kind, func.count(Lyrics.track_id))
        .join(TrackFile, (TrackFile.track_id == Lyrics.track_id) & TrackFile.main.is_(True))
        .group_by(Lyrics.kind)
    )).all())
    locked_synced = int((await s.scalar(
        select(func.count(Track.id))
        .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .join(Lyrics, Lyrics.track_id == Track.id)
        .join(TrackAudioAnalysis, TrackAudioAnalysis.file_uid == TrackFile.uid)
        .where(
            Lyrics.kind.in_(("synced", "plain")),
            TrackAudioAnalysis.lyrics_match_ratio >= 0.55,
            TrackAudioAnalysis.aligner_ver < vocal.CURRENT_ALIGNER_VER,
        )
    )) or 0)

    items = list((await s.scalars(
        select(LyricLabItem).order_by(
            (LyricLabItem.bucket == "custom").desc(),
            LyricLabItem.bucket.asc(),
            LyricLabItem.track_id.desc(),
        )
    )).all())
    tids = [it.track_id for it in items]
    card_map = await cards.read(s, tids) if tids else {}
    live_lyrics = {
        r.track_id: r
        for r in (await s.scalars(select(Lyrics).where(Lyrics.track_id.in_(tids)))).all()
    } if tids else {}

    views: list[LabRowView] = []
    for it in items:
        raw_card = card_map.get(it.track_id)
        if raw_card is None:
            t_obj = await s.get(Track, it.track_id)
            if t_obj is None:
                continue
            card = cards.track_with_file(t_obj)
        else:
            card = NdSongOut.model_validate(raw_card)
        live = live_lyrics.get(it.track_id)
        is_applied = bool(
            it.status == "ready"
            and live is not None
            and live.kind == it.after_kind
            and live.offset_ms == it.after_offset_ms
            and (
                (it.after_text_id is not None and live.text_id == it.after_text_id and live.timing_id == it.after_timing_id)
                or (it.after_text_id is not None and live.text_id == it.after_text_id and live.lines_json == it.after_lines_json)
            )
        )
        views.append(LabRowView(item=it, card=card, applied=is_applied))

    queued_count = sum(1 for it in items if it.status in ("queued", "running"))
    ready_count = sum(1 for it in items if it.status == "ready")
    good_count = sum(1 for it in items if it.verdict == "good")
    bad_count = sum(1 for it in items if it.verdict == "bad")

    return LabOverview(
        auto_v2=auto_v2,
        running=running,
        current_track_id=_current_track_id if running else None,
        queued_count=queued_count,
        ready_count=ready_count,
        good_count=good_count,
        bad_count=bad_count,
        stats=LabStats(
            total_filed=total_filed,
            word_count=int(kind_counts.get("word", 0)),
            synced_count=int(kind_counts.get("synced", 0)),
            plain_count=int(kind_counts.get("plain", 0)),
            none_count=int(kind_counts.get("none", 0)),
            locked_synced_count=locked_synced,
        ),
        items=views,
    )
