"""Two-stage verification of stored lyrics against Whisper vocal transcripts.

Stage 1 (pure math, zero LLM cost):
- Strips known Whisper YouTube-subtitle hallucinations («Субтитры сделал DimaTorzok», «ご視聴ありがとうございました», …).
- Computes short-side n-gram containment (character 4-grams for Latin/Cyrillic; space-stripped character 2-grams for
  CJK), which tolerates partial Whisper coverage (VAD cuts/repeats) and phonetic transcription typos.
- Clearly matching (`>= 0.40`) or unusable/hallucinated transcripts never trigger `wrong_lyrics`.
- Clearly mismatched same-script pairs (`< 0.14`) trigger `wrong_lyrics` directly.

Stage 2 (batched LLM arbiter, cached in `TidyAsked`):
- Only the narrow grey zone (`0.14 .. 0.40`, or cross-script CJK such as Romaji lyrics vs Japanese Whisper) is sent to
  `ai.ask(..., "vocal_lyrics", ...)` to distinguish «same song with noisy vocals» from «wrong song / different version /
  ad-spam».
"""

from __future__ import annotations

import asyncio
import logging
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import acoustic, verify, vocal_candidates
from app.library.layout import library_abs
from app.lyrics.vocal_math import (
    MIN_VOCAL_RATIO_WRONG,
    MIN_WHISPER_TOKENS,
    MIN_WHISPER_UNIQUE,
    SIMILARITY_SAME,
    SIMILARITY_WRONG,
    MatchBucket,
    classify_match,
    distinctive_word_overlap,
    is_hallucination_line,
    is_looping_hallucination,
    is_whisper_usable,
    strip_whisper_hallucinations,
    vocal_lyrics_similarity,
)
from app.models.base import utcnow
from app.models.library import Track, TrackAudioAnalysis, TrackFile
from app.models.lyrics import Lyrics
from app.models.tidy import TidyProposal
from app.tidy import ai, kind_common, kind_files, kinds
from app.tidy.scan_subjects import albums_of, track_show, with_open_proposal

__all__ = [
    "MIN_VOCAL_RATIO_WRONG",
    "MIN_WHISPER_TOKENS",
    "MIN_WHISPER_UNIQUE",
    "SIMILARITY_SAME",
    "SIMILARITY_WRONG",
    "MatchBucket",
    "classify_match",
    "is_hallucination_line",
    "is_looping_hallucination",
    "is_whisper_usable",
    "reconcile_wrong_lyrics",
    "strip_whisper_hallucinations",
    "vocal_lyrics_similarity",
]

log = logging.getLogger(__name__)

_FALSE_WRONG_LYRICS_WHY_RE = re.compile(
    r"текст\s+не\s+распознан"
    r"|whisper\s+(?:выдал\s+служебный|выдаёт\s+в\s+основном|распознал\s+в\s+основном"
    r"|распознал\s+только\s+повтор|сильно\s+искажён|слышит\s+те\s+же\s+слова)"
    r"|в\s+конце\s+whisper\s+звучит\s+реклама"
    r"|есть\s+в\s+whisper"
    r"|сохранённый\s+текст\s*[—–-]\s*ромадзи",
    re.I,
)


def _transcript_texts(transcript_json: object) -> list[str]:
    if not isinstance(transcript_json, list):
        return []
    return [str(item.get("text") or "") for item in transcript_json if isinstance(item, dict) and item.get("text")]


def _verdict_why(verdict: str, reason: str, pct: int) -> str:
    prefix = {
        "wrong_song": "Другая песня или заглушка вместо текста",
        "different_version": "Другая версия песни или заметно отличается куплет",
        "has_ads": "В тексте посторонний мусор/реклама",
    }.get(verdict, f"Текст не совпадает с вокалом (сходство {pct}%)")
    detail = reason.strip()
    if detail:
        return f"{prefix}: {detail}"[:290]
    return prefix


def _is_troll_placeholder_lyrics(l_lines: list[str], w_lines: list[str], *, vocal_ratio: float | None) -> bool:
    """True when stored lyrics are a 1-2 line placeholder/troll stub while Whisper heard a full vocal song."""
    if vocal_ratio is not None and vocal_ratio < MIN_VOCAL_RATIO_WRONG:
        return False
    non_empty = [" ".join(ln.casefold().split()) for ln in l_lines if ln and ln.strip()]
    unique_lines = set(non_empty)
    l_words = re.findall(r"\w+", " ".join(non_empty))
    w_words = re.findall(r"\w+", " ".join(w_lines))
    return len(unique_lines) <= 2 and len(l_words) <= 10 and len(w_words) >= 24


async def _corroborated_external_lyric_sources(
    s: AsyncSession, track_id: int, l_lines: list[str], primary_source: str | None, *, text_id: int | None = None,
) -> int:
    """Count distinct external human/catalog lyric providers corroborating `l_lines`."""
    ext_count, _is_manual_lt = await vocal_candidates.corroborated_external_sources(
        s, track_id, l_lines, primary_source=primary_source, text_id=text_id,
    )
    return ext_count


async def _audit_open_wrong_lyrics(
    s: AsyncSession,
) -> tuple[
    int,
    int,
    set[int],
    dict[int, tuple[TidyProposal, Track, Lyrics, TrackAudioAnalysis, float, list[str], list[str]]],
]:
    dropped = created = 0
    open_rows = (await s.execute(
        select(TidyProposal, Track, Lyrics, TrackFile, TrackAudioAnalysis)
        .join(Track, Track.id == TidyProposal.subject_id)
        .outerjoin(Lyrics, Lyrics.track_id == Track.id)
        .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .outerjoin(TrackAudioAnalysis, TrackAudioAnalysis.file_uid == TrackFile.uid)
        .where(TidyProposal.kind == "wrong_lyrics", TidyProposal.state == "open")
    )).all()
    wf_busy = await with_open_proposal(s, kind="wrong_file") if open_rows else set()
    open_albums = await albums_of(s, [tr for _, tr, _, _, _ in open_rows]) if open_rows else {}

    grey_open: dict[int, tuple[TidyProposal, Track, Lyrics, TrackAudioAnalysis, float, list[str], list[str]]] = {}
    open_ids: set[int] = set()
    for prop, track, lyr, main_file, analysis in open_rows:
        open_ids.add(track.id)
        prop_uid = (prop.was_json or {}).get("file_uid")
        if (
            lyr is None
            or lyr.kind == "none"
            or main_file is None
            or analysis is None
            or (prop_uid is not None and prop_uid != main_file.uid)
            or (prop_uid is None and kind_files.acquired_after_proposal(main_file.acquired_at, prop.created_at))
        ):
            await s.delete(prop)
            dropped += 1
            continue
        if prop.by == "ai" and prop.why and _FALSE_WRONG_LYRICS_WHY_RE.search(prop.why):
            await s.delete(prop)
            dropped += 1
            continue
        l_lines = kind_common.text_lines(lyr)
        raw_w_lines = _transcript_texts(analysis.transcript_json)
        vr = float(analysis.vocal_ratio) if analysis.vocal_ratio is not None else None
        w_lines = strip_whisper_hallucinations(raw_w_lines) if l_lines and (vr is None or vr >= 0.08) else []
        bucket, score = classify_match(l_lines, raw_w_lines, vocal_ratio=vr, cleaned_w=w_lines)
        if bucket in ("same", "unusable"):
            await s.delete(prop)
            dropped += 1
            continue
        dist_overlap, dist_words = distinctive_word_overlap(l_lines, raw_w_lines, title=track.title, cleaned_w=w_lines)
        if bucket == "wrong" and ((dist_words >= 5 and dist_overlap >= 0.35) or (dist_words >= 8 and dist_overlap >= 0.28)):
            bucket = "grey"
        if dist_words >= 10 and dist_overlap >= 0.65:
            await s.delete(prop)
            dropped += 1
            continue
        if _is_troll_placeholder_lyrics(l_lines, w_lines, vocal_ratio=vr):
            prop.sure = True
            prop.by = "rule"
            prop.why = "Заглушка из 1–2 строк вместо текста песни"
            continue
        target = await vocal_candidates.load_track_lyrics_target(s, track.id)
        mismatch = (
            vocal_candidates.evaluate_consensus_mismatch(target, raw_w_lines, vocal_ratio=vr)
            if target is not None
            else None
        )
        if mismatch is not None:
            sim_prev = main_file.preview_likeness
            if sim_prev is None and main_file.preview_checked_at is None and acoustic.available():
                fpath = library_abs(main_file.path)
                if await asyncio.to_thread(fpath.is_file):
                    cat = track.catalog if isinstance(track.catalog, dict) else {}
                    p_url = cat.get("preview_url") if isinstance(cat.get("preview_url"), str) else None
                    pref = await verify.fetch_preview_ref(ref=track.ref, preview_url=p_url, isrc=track.isrc)
                    if pref is not None:
                        sim_prev = await verify.preview_likeness(fpath, pref)
                        main_file.preview_likeness = sim_prev
                        main_file.preview_checked_at = utcnow()
            if sim_prev is None or sim_prev < verify.PREVIEW_MATCH:
                if ("track", track.id) not in wf_busy:
                    created += await kinds.offer(
                        s,
                        kind="wrong_file",
                        subject_type="track",
                        subject_id=track.id,
                        was={"file_uid": main_file.uid},
                        to={"action": "replace"},
                        show={
                            **track_show(track, open_albums),
                            "file_uid": main_file.uid,
                            "preview_sim": sim_prev,
                            "source": main_file.source,
                            "bitrate_kbps": main_file.bitrate_kbps,
                            "codec": main_file.codec,
                        },
                        by="rule",
                        sure=False,
                        why=vocal_candidates.format_consensus_wrong_file_why(mismatch, preview_sim=sim_prev),
                    )
                    wf_busy.add(("track", track.id))
                await s.delete(prop)
                dropped += 1
                continue
        if bucket == "grey":
            grey_open[track.id] = (prop, track, lyr, analysis, score, l_lines, w_lines)
    return created, dropped, open_ids, grey_open


async def _collect_new_grey_tracks(
    s: AsyncSession,
    open_ids: set[int],
) -> dict[int, tuple[Track, Lyrics, TrackAudioAnalysis, float, list[str], list[str]]]:
    grey_new: dict[int, tuple[Track, Lyrics, TrackAudioAnalysis, float, list[str], list[str]]] = {}
    busy = await with_open_proposal(s, kind="wrong_lyrics")
    analysis_rows = (await s.execute(
        select(TrackAudioAnalysis, Track, Lyrics)
        .join(TrackFile, (TrackFile.uid == TrackAudioAnalysis.file_uid) & TrackFile.main.is_(True))
        .join(Track, Track.id == TrackFile.track_id)
        .join(Lyrics, Lyrics.track_id == Track.id)
        .where(
            Lyrics.kind != "none",
            Lyrics.source != "manual",
            TrackAudioAnalysis.vocal_ratio >= 0.08,
            TrackAudioAnalysis.lyrics_match_ratio.is_not(None),
            TrackAudioAnalysis.lyrics_match_ratio < SIMILARITY_SAME,
        )
    )).all()
    for analysis, track, lyr in analysis_rows:
        if track.id in open_ids or ("track", track.id) in busy or track.id in grey_new:
            continue
        l_lines = kind_common.text_lines(lyr)
        raw_w_lines = _transcript_texts(analysis.transcript_json)
        w_lines = strip_whisper_hallucinations(raw_w_lines)
        vr = float(analysis.vocal_ratio) if analysis.vocal_ratio is not None else None
        bucket, score = classify_match(l_lines, raw_w_lines, vocal_ratio=vr, cleaned_w=w_lines)
        if bucket == "grey":
            grey_new[track.id] = (track, lyr, analysis, score, l_lines, w_lines)
    return grey_new


async def _arbitrate_grey_zone(
    s: AsyncSession,
    budget: ai.Budget,
    grey_open: dict[int, tuple[TidyProposal, Track, Lyrics, TrackAudioAnalysis, float, list[str], list[str]]],
    grey_new: dict[int, tuple[Track, Lyrics, TrackAudioAnalysis, float, list[str], list[str]]],
) -> tuple[int, int]:
    questions: list[dict[str, object]] = [
        {
            "id": tid,
            "artist": track.artist,
            "title": track.title,
            "similarity": score,
            "lyrics": "\n".join(l_lines[:12])[:450],
            "whisper": "\n".join(w_lines[:12])[:450],
        }
        for tid, (_, track, _, _, score, l_lines, w_lines) in grey_open.items()
    ]
    questions.extend(
        {
            "id": tid,
            "artist": track.artist,
            "title": track.title,
            "similarity": score,
            "lyrics": "\n".join(l_lines[:12])[:450],
            "whisper": "\n".join(w_lines[:12])[:450],
        }
        for tid, (track, _, _, score, l_lines, w_lines) in grey_new.items()
    )
    if not questions:
        return 0, 0
    created = dropped = 0
    answers = await ai.ask(s, budget, "vocal_lyrics", questions)
    still_unasked = {int(q["id"]) for q in await ai.unasked(s, "vocal_lyrics", questions)}
    by_id = {int(item["id"]): item for item in answers if isinstance(item.get("id"), int)}

    # Open grey-zone proposals that were actually evaluated by the AI (not in `still_unasked`) and NOT flagged -> same song!
    for tid, (prop, _track, _lyr, _analysis, score, _l_lines, _w_lines) in grey_open.items():
        ans = by_id.get(tid)
        if ans is None:
            if tid not in still_unasked:
                await s.delete(prop)
                dropped += 1
            continue
        verdict = str(ans.get("verdict") or "wrong_song")
        prop.by = "ai"
        prop.why = _verdict_why(verdict, str(ans.get("why") or ""), round(score * 100))

    # Newly confirmed grey-zone mismatches -> create `wrong_lyrics` proposals.
    new_tracks = [grey_new[tid][0] for tid in by_id if tid in grey_new]
    albums = await albums_of(s, new_tracks) if new_tracks else {}
    for tid, ans in by_id.items():
        if tid not in grey_new:
            continue
        track, lyr, analysis, score, _l_lines, w_lines = grey_new[tid]
        transcript = analysis.transcript_json if isinstance(analysis.transcript_json, list) else []
        if not transcript:
            continue
        verdict = str(ans.get("verdict") or "wrong_song")
        why = _verdict_why(verdict, str(ans.get("why") or ""), round(score * 100))
        created += await kinds.offer(
            s,
            kind="wrong_lyrics",
            subject_type="track",
            subject_id=track.id,
            was={"hash": kind_common.text_hash(lyr), "variant_id": lyr.variant_id, "file_uid": analysis.file_uid},
            to={"clear": True},
            show={
                **track_show(track, albums),
                "match_ratio": score,
                "whisper_preview": "\n".join(w_lines[:4]),
            },
            by="ai",
            sure=False,
            why=why,
        )
    return created, dropped


async def reconcile_wrong_lyrics(s: AsyncSession, budget: ai.Budget | None) -> tuple[int, int]:
    """Audit open `wrong_lyrics` proposals and arbitrate grey-zone tracks via LLM (`task='vocal_lyrics'`).

    Returns `(created_count, dropped_count)`:
    - False open proposals (`same` / `unusable` by math, or cleared as `same` by LLM) are deleted immediately.
    - 1-2 line troll/placeholder lyrics on full vocal tracks are marked `sure=True` for automatic clearing.
    - Corroborated multi-source lyrics (`>= 2` providers) whose audio file fails catalog preview are routed to
      `wrong_file` so accurate lyrics are never deleted because of a mis-downloaded audio file.
    """
    created, dropped, open_ids, grey_open = await _audit_open_wrong_lyrics(s)
    if budget is not None and budget.left:
        grey_new = await _collect_new_grey_tracks(s, open_ids)
        ai_created, ai_dropped = await _arbitrate_grey_zone(s, budget, grey_open, grey_new)
        created += ai_created
        dropped += ai_dropped
    if dropped or created:
        await s.flush()
    return created, dropped
