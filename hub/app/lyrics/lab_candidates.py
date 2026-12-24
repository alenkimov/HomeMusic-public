"""Diagnostic bucket selection and source labels for the Shadow Lyrics & Karaoke Stand."""

from __future__ import annotations

import statistics
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import vocal
from app.lyrics import archive, clean
from app.lyrics.providers import TITLES
from app.models.library import Track, TrackAudioAnalysis, TrackFile
from app.models.lyrics import Lyrics, LyricsVariant

LabBucket = Literal["locked_synced", "timing_conflict", "wrong_lyrics", "edge_ads", "custom"]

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
