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

import logging
import re
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.lyrics import archive, parse
from app.models.library import Track, TrackAudioAnalysis
from app.models.lyrics import Lyrics
from app.models.tidy import TidyProposal
from app.tidy import ai, kind_common, kinds
from app.tidy.scan_subjects import albums_of, track_show, with_open_proposal

log = logging.getLogger(__name__)

SIMILARITY_SAME = 0.40
SIMILARITY_WRONG = 0.14
MIN_WHISPER_TOKENS = 12
MIN_WHISPER_UNIQUE = 6

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_WORD_RE = re.compile(r"[\w']+", re.UNICODE)
_HALLUCINATION_RE = re.compile(
    r"(?:"
    r"субтитр\w*\s+(?:с?делал|создавал|подготовил|добавил)\w*"
    r"|редактор\s+субтитр\w*"
    r"|dimatorzok"
    r"|продолжение\s+следует"
    r"|подписывайтесь\s+на\s+(?:мой\s+)?канал"
    r"|спасибо\s+за\s+просмотр"
    r"|thanks?\s+for\s+watching"
    r"|please\s+subscribe"
    r"|like\s+and\s+subscribe"
    r"|ご\s*視\s*聴\s*あ\s*り\s*が\s*と\s*う"
    r"|mbc\s*뉴스"
    r")",
    re.I,
)

MatchBucket = Literal["same", "grey", "wrong", "unusable"]


def is_hallucination_line(text: str) -> bool:
    """True for known Whisper YouTube-subtitle boilerplate hallucinations."""
    return bool(_HALLUCINATION_RE.search(text))


def strip_whisper_hallucinations(lines: list[str]) -> list[str]:
    """Remove boilerplate Whisper hallucination segments while keeping real sung lines."""
    out: list[str] = []
    for line in lines:
        cleaned = _HALLUCINATION_RE.sub("", line).strip(" -–—.,:;!?/\\")
        if cleaned:
            out.append(cleaned)
    return out


def _cjk_ratio(text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    return len(_CJK_RE.findall(text)) / len(letters)


def _ngrams(text: str, n: int) -> set[str]:
    if len(text) < n:
        return {text} if text else set()
    return {text[i : i + n] for i in range(len(text) - n + 1)}


def is_whisper_usable(whisper_lines: list[str]) -> bool:
    """True when the cleaned Whisper transcript has enough real, non-repetitive content to judge stored lyrics."""
    cleaned = strip_whisper_hallucinations(whisper_lines)
    raw = " ".join(cleaned).casefold().replace("ё", "е")
    if _cjk_ratio(raw) >= 0.25:
        chars = [ch for ch in raw if ch.isalnum()]
        return len(chars) >= 16 and len(set(chars)) >= 6
    toks = _WORD_RE.findall(raw)
    return len(toks) >= MIN_WHISPER_TOKENS and len(set(toks)) >= MIN_WHISPER_UNIQUE


def vocal_lyrics_similarity(lyrics_lines: list[str], whisper_lines: list[str]) -> tuple[float, bool]:
    """Return `(containment_score, cross_script_cjk)` between stored lyrics and Whisper transcript."""
    cleaned_w = strip_whisper_hallucinations(whisper_lines)
    l_raw = " ".join(lyrics_lines).casefold().replace("ё", "е")
    w_raw = " ".join(cleaned_w).casefold().replace("ё", "е")
    l_cjk, w_cjk = _cjk_ratio(l_raw), _cjk_ratio(w_raw)
    cross_script_cjk = (l_cjk >= 0.25) != (w_cjk >= 0.25)
    if l_cjk >= 0.25 and w_cjk >= 0.25:
        l_clean = "".join(re.findall(r"\w+", l_raw))
        w_clean = "".join(re.findall(r"\w+", w_raw))
        g_l, g_w = _ngrams(l_clean, 2), _ngrams(w_clean, 2)
    else:
        l_clean = " ".join(_WORD_RE.findall(l_raw))
        w_clean = " ".join(_WORD_RE.findall(w_raw))
        g_l, g_w = _ngrams(l_clean, 4), _ngrams(w_clean, 4)
    denom = min(len(g_l), len(g_w))
    if denom == 0:
        return 0.0, cross_script_cjk
    return round(len(g_l & g_w) / denom, 4), cross_script_cjk


def classify_match(lyrics_lines: list[str], whisper_lines: list[str]) -> tuple[MatchBucket, float]:
    """Classify a `(lyrics, whisper)` pair into `same`, `grey`, `wrong`, or `unusable` plus its similarity score."""
    if not lyrics_lines or not is_whisper_usable(whisper_lines):
        return "unusable", 0.0
    score, cross_script = vocal_lyrics_similarity(lyrics_lines, whisper_lines)
    if score >= SIMILARITY_SAME:
        return "same", score
    if score < SIMILARITY_WRONG and not cross_script:
        return "wrong", score
    return "grey", score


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


async def reconcile_wrong_lyrics(s: AsyncSession, budget: ai.Budget | None) -> tuple[int, int]:
    """Audit open `wrong_lyrics` proposals and arbitrate grey-zone tracks via LLM (`task='vocal_lyrics'`).

    Returns `(created_count, dropped_count)`:
    - False open proposals (`same` / `unusable` by math, or cleared as `same` by LLM) are deleted immediately.
    - Confirmed grey-zone mismatches get a `wrong_lyrics` proposal (or an updated AI explanation if already open).
    """
    dropped = 0
    created = 0

    open_rows = (await s.execute(
        select(TidyProposal, Track, Lyrics, TrackAudioAnalysis)
        .join(Track, Track.id == TidyProposal.subject_id)
        .outerjoin(Lyrics, Lyrics.track_id == Track.id)
        .outerjoin(TrackAudioAnalysis, TrackAudioAnalysis.track_id == Track.id)
        .where(TidyProposal.kind == "wrong_lyrics", TidyProposal.state == "open")
    )).all()

    grey_open: dict[int, tuple[TidyProposal, Track, Lyrics, TrackAudioAnalysis, float, list[str], list[str]]] = {}
    open_ids: set[int] = set()
    for prop, track, lyr, analysis in open_rows:
        open_ids.add(track.id)
        if lyr is None or lyr.kind == "none" or analysis is None:
            await s.delete(prop)
            dropped += 1
            continue
        l_lines = kind_common.text_lines(lyr)
        w_lines = strip_whisper_hallucinations(_transcript_texts(analysis.transcript_json))
        bucket, score = classify_match(l_lines, w_lines)
        if bucket in ("same", "unusable"):
            await s.delete(prop)
            dropped += 1
        elif bucket == "grey":
            grey_open[track.id] = (prop, track, lyr, analysis, score, l_lines, w_lines)

    grey_new: dict[int, tuple[Track, Lyrics, TrackAudioAnalysis, float, list[str], list[str]]] = {}
    if budget is not None and budget.left:
        busy = await with_open_proposal(s, "wrong_lyrics")
        analysis_rows = (await s.execute(
            select(TrackAudioAnalysis, Track, Lyrics)
            .join(Track, Track.id == TrackAudioAnalysis.track_id)
            .join(Lyrics, Lyrics.track_id == Track.id)
            .where(
                Lyrics.kind != "none",
                TrackAudioAnalysis.vocal_ratio >= 0.08,
                TrackAudioAnalysis.lyrics_match_ratio.is_not(None),
                TrackAudioAnalysis.lyrics_match_ratio < SIMILARITY_SAME,
            )
        )).all()
        for analysis, track, lyr in analysis_rows:
            if track.id in open_ids or ("track", track.id) in busy or track.id in grey_new:
                continue
            l_lines = kind_common.text_lines(lyr)
            w_lines = strip_whisper_hallucinations(_transcript_texts(analysis.transcript_json))
            bucket, score = classify_match(l_lines, w_lines)
            if bucket == "grey":
                grey_new[track.id] = (track, lyr, analysis, score, l_lines, w_lines)

    questions: list[dict[str, object]] = []
    for tid, (_, track, _, _, score, l_lines, w_lines) in grey_open.items():
        questions.append({
            "id": tid,
            "artist": track.artist,
            "title": track.title,
            "similarity": score,
            "lyrics": "\n".join(l_lines[:18])[:700],
            "whisper": "\n".join(w_lines[:18])[:700],
        })
    for tid, (track, _, _, score, l_lines, w_lines) in grey_new.items():
        questions.append({
            "id": tid,
            "artist": track.artist,
            "title": track.title,
            "similarity": score,
            "lyrics": "\n".join(l_lines[:18])[:700],
            "whisper": "\n".join(w_lines[:18])[:700],
        })

    if budget is not None and budget.left and questions:
        to_ask = await ai.unasked(s, "vocal_lyrics", questions)
        asked_ids = {int(q["id"]) for q in to_ask}
        answers = await ai.ask(s, budget, "vocal_lyrics", questions)
        by_id = {int(item["id"]): item for item in answers if isinstance(item.get("id"), int)}

        # Open grey-zone proposals that were evaluated by the AI and NOT flagged as wrong -> confirmed same song!
        for tid, (prop, _track, _lyr, _analysis, score, _l_lines, _w_lines) in grey_open.items():
            ans = by_id.get(tid)
            if ans is None:
                if tid in asked_ids or not any(int(q["id"]) == tid for q in to_ask):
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
            plain_w = parse.plain_of(transcript, None)
            w_variant = await archive.keep(
                s, track.id, "whisper", "word", transcript, plain_w,
                details={"vocal_ratio": float(analysis.vocal_ratio or 0.0)},
            )
            verdict = str(ans.get("verdict") or "wrong_song")
            why = _verdict_why(verdict, str(ans.get("why") or ""), round(score * 100))
            offered = await kinds.offer(
                s,
                kind="wrong_lyrics",
                subject_type="track",
                subject_id=track.id,
                was={"hash": kind_common.text_hash(lyr), "variant_id": lyr.variant_id},
                to={"variant_id": w_variant.id},
                show={
                    **track_show(track, albums),
                    "match_ratio": score,
                    "whisper_preview": "\n".join(w_lines[:4]),
                },
                by="ai",
                sure=False,
                why=why,
            )
            created += offered

    if dropped or created:
        await s.flush()
    return created, dropped
