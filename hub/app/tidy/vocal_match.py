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
from collections import Counter
from functools import lru_cache
from typing import Literal

import pykakasi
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
MIN_VOCAL_RATIO_WRONG = 0.12

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_JP_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_WORD_RE = re.compile(r"[\w']+", re.UNICODE)
_ALNUM_WORD_RE = re.compile(r"\w+", re.UNICODE)


@lru_cache(maxsize=1)
def _kakasi() -> pykakasi.kakasi:
    return pykakasi.kakasi()


def _to_romaji(text: str) -> str:
    """Convert Japanese Hiragana/Katakana/Kanji text to space-separated Hepburn Romaji via `pykakasi`."""
    if not _JP_RE.search(text):
        return text
    parts = [str(item.get("hepburn") or "") for item in _kakasi().convert(text)]
    return " ".join(p.strip() for p in parts if p.strip())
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
    r"|チャンネル登録(?:よろしく)?(?:お願いします)?"
    r"|作詞作曲編曲[^\s]*"
    r"|mbc\s*뉴스"
    r")",
    re.I,
)
_FALSE_WRONG_LYRICS_WHY_RE = re.compile(
    r"текст\s+не\s+распознан"
    r"|whisper\s+(?:выдал\s+служебный|выдаёт\s+в\s+основном|распознал\s+в\s+основном"
    r"|распознал\s+только\s+повтор|сильно\s+искажён|слышит\s+те\s+же\s+слова)"
    r"|в\s+конце\s+whisper\s+звучит\s+реклама"
    r"|есть\s+в\s+whisper"
    r"|сохранённый\s+текст\s*[—–-]\s*ромадзи",
    re.I,
)

MatchBucket = Literal["same", "grey", "wrong", "unusable"]


def is_hallucination_line(text: str) -> bool:
    """True for known Whisper YouTube-subtitle boilerplate hallucinations."""
    return bool(_HALLUCINATION_RE.search(text))


def strip_whisper_hallucinations(lines: list[str]) -> list[str]:
    """Remove boilerplate Whisper hallucination segments and collapse 3+ consecutive identical loop lines."""
    out: list[str] = []
    prev_norm = ""
    streak = 0
    for line in lines:
        cleaned = _HALLUCINATION_RE.sub("", line).strip(" -–—.,:;!?/\\")
        if not cleaned:
            continue
        norm = " ".join(_WORD_RE.findall(cleaned.casefold()))
        if norm and norm == prev_norm:
            streak += 1
            if streak >= 2:
                continue  # collapse Whisper loop repetitions (3+ identical consecutive lines)
        else:
            prev_norm = norm
            streak = 0
        out.append(cleaned)
    return out


def is_looping_hallucination(whisper_lines: list[str]) -> bool:
    """True when Whisper got stuck repeating a short phrase (low lexical diversity or dominant n-gram loop)."""
    raw = " ".join(whisper_lines).casefold().replace("ё", "е")
    if _cjk_ratio(raw) >= 0.25:
        chars = [ch for ch in raw if ch.isalnum()]
        if len(chars) >= 24 and len(set(chars)) / len(chars) < 0.18:
            return True
        bigrams = ["".join(chars[i : i + 2]) for i in range(len(chars) - 1)]
        if len(bigrams) >= 20:
            top_count = Counter(bigrams).most_common(1)[0][1]
            if top_count >= 10 and top_count / len(bigrams) >= 0.35:
                return True
        return False
    toks = _WORD_RE.findall(raw)
    if len(toks) < MIN_WHISPER_TOKENS:
        return False
    if len(set(toks)) / len(toks) < 0.22:
        return True
    if len(toks) >= 16:
        for n in (2, 3):
            grams = [tuple(toks[i : i + n]) for i in range(len(toks) - n + 1)]
            top_count = Counter(grams).most_common(1)[0][1]
            if top_count >= 6 and top_count / len(grams) >= 0.40:
                return True
    return False


def _cjk_ratio(text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    return len(_CJK_RE.findall(text)) / len(letters)


def _ngrams(text: str, n: int) -> set[str]:
    if len(text) < n:
        return {text} if text else set()
    return {text[i : i + n] for i in range(len(text) - n + 1)}


def is_whisper_usable(whisper_lines: list[str], *, cleaned: list[str] | None = None) -> bool:
    """True when the cleaned Whisper transcript has enough real, non-repetitive content to judge stored lyrics."""
    if is_looping_hallucination(whisper_lines):
        return False
    cleaned = cleaned if cleaned is not None else strip_whisper_hallucinations(whisper_lines)
    if cleaned != whisper_lines and is_looping_hallucination(cleaned):
        return False
    raw = " ".join(cleaned).casefold().replace("ё", "е")
    if _cjk_ratio(raw) >= 0.25:
        chars = [ch for ch in raw if ch.isalnum()]
        return len(chars) >= 16 and len(set(chars)) >= 6
    toks = _WORD_RE.findall(raw)
    return len(toks) >= MIN_WHISPER_TOKENS and len(set(toks)) >= MIN_WHISPER_UNIQUE


def vocal_lyrics_similarity(
    lyrics_lines: list[str],
    whisper_lines: list[str],
    *,
    cleaned_w: list[str] | None = None,
) -> tuple[float, bool]:
    """Return `(containment_score, cross_script_cjk)` between stored lyrics and Whisper transcript.

    When one side is Japanese script and the other is Latin Romaji, romanizes the Japanese side via `pykakasi`
    so matching Romaji lyrics are scored directly without wasting LLM calls.
    """
    cleaned_w = cleaned_w if cleaned_w is not None else strip_whisper_hallucinations(whisper_lines)
    l_raw = " ".join(lyrics_lines).casefold().replace("ё", "е")
    w_raw = " ".join(cleaned_w).casefold().replace("ё", "е")
    l_cjk, w_cjk = _cjk_ratio(l_raw), _cjk_ratio(w_raw)
    cross_script_cjk = (l_cjk >= 0.25) != (w_cjk >= 0.25)
    if l_cjk >= 0.25 and w_cjk >= 0.25:
        l_clean = "".join(_ALNUM_WORD_RE.findall(l_raw))
        w_clean = "".join(_ALNUM_WORD_RE.findall(w_raw))
        g_l, g_w = _ngrams(l_clean, 2), _ngrams(w_clean, 2)
    else:
        if cross_script_cjk:
            if w_cjk >= 0.25 and _JP_RE.search(w_raw):
                w_raw = _to_romaji(w_raw).casefold()
            elif l_cjk >= 0.25 and _JP_RE.search(l_raw):
                l_raw = _to_romaji(l_raw).casefold()
        l_clean = " ".join(_WORD_RE.findall(l_raw))
        w_clean = " ".join(_WORD_RE.findall(w_raw))
        g_l, g_w = _ngrams(l_clean, 4), _ngrams(w_clean, 4)
    denom = min(len(g_l), len(g_w))
    if denom == 0:
        return 0.0, cross_script_cjk
    return round(len(g_l & g_w) / denom, 4), cross_script_cjk


def classify_match(
    lyrics_lines: list[str],
    whisper_lines: list[str],
    *,
    vocal_ratio: float | None = None,
    cleaned_w: list[str] | None = None,
) -> tuple[MatchBucket, float]:
    """Classify a `(lyrics, whisper)` pair into `same`, `grey`, `wrong`, or `unusable` plus its similarity score."""
    if not lyrics_lines or (vocal_ratio is not None and vocal_ratio < 0.08):
        return "unusable", 0.0
    cleaned_w = cleaned_w if cleaned_w is not None else strip_whisper_hallucinations(whisper_lines)
    if not is_whisper_usable(whisper_lines, cleaned=cleaned_w):
        return "unusable", 0.0
    score, cross_script = vocal_lyrics_similarity(lyrics_lines, whisper_lines, cleaned_w=cleaned_w)
    if score >= SIMILARITY_SAME:
        return "same", score
    if score < SIMILARITY_WRONG and not cross_script:
        if vocal_ratio is not None and (
            vocal_ratio < MIN_VOCAL_RATIO_WRONG
            or (vocal_ratio < 0.20 and len(cleaned_w) <= 8)
        ):
            return "grey", score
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
        elif bucket == "grey":
            grey_open[track.id] = (prop, track, lyr, analysis, score, l_lines, w_lines)

    grey_new: dict[int, tuple[Track, Lyrics, TrackAudioAnalysis, float, list[str], list[str]]] = {}
    if budget is not None and budget.left:
        busy = await with_open_proposal(s, kind="wrong_lyrics")
        analysis_rows = (await s.execute(
            select(TrackAudioAnalysis, Track, Lyrics)
            .join(Track, Track.id == TrackAudioAnalysis.track_id)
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
            bucket, score = classify_match(l_lines, raw_w_lines, vocal_ratio=vr)
            if bucket == "grey":
                grey_new[track.id] = (track, lyr, analysis, score, l_lines, w_lines)

    questions: list[dict[str, object]] = []
    for tid, (_, track, _, _, score, l_lines, w_lines) in grey_open.items():
        questions.append({
            "id": tid,
            "artist": track.artist,
            "title": track.title,
            "similarity": score,
            "lyrics": "\n".join(l_lines[:12])[:450],
            "whisper": "\n".join(w_lines[:12])[:450],
        })
    for tid, (track, _, _, score, l_lines, w_lines) in grey_new.items():
        questions.append({
            "id": tid,
            "artist": track.artist,
            "title": track.title,
            "similarity": score,
            "lyrics": "\n".join(l_lines[:12])[:450],
            "whisper": "\n".join(w_lines[:12])[:450],
        })

    if budget is not None and budget.left and questions:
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
