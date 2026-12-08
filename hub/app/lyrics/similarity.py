"""Lyric similarity, cover/duplicate detection by text, and fuzzy memory search over library lyrics."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.library import Track, TrackAudioAnalysis, TrackFile
from app.models.lyrics import Lyrics

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)
MIN_WORDS_SIM = 15
MIN_WORDS_TWINS = 25


@dataclass(frozen=True)
class SimilarLyricTrack:
    track_id: int
    artist: str
    title: str
    album: str | None
    jaccard: float
    containment: float
    kind: str  # "same_lyrics" | "similar_lyrics"


@dataclass(frozen=True)
class FuzzyLyricHit:
    track_id: int
    artist: str
    title: str
    album: str | None
    snippet: str
    score: float


def word_tokens(text: str) -> list[str]:
    """Normalized word list (Unicode letters/digits, `ё -> е`)."""
    return [m.group(0).casefold().replace("ё", "е") for m in _WORD_RE.finditer(text)]


def shingles(text: str, *, k: int = 3) -> set[str]:
    """Word k-shingles for fast near-duplicate / cover lyrics comparison."""
    toks = word_tokens(text)
    if len(toks) < k:
        return {" ".join(toks)} if toks else set()
    return {" ".join(toks[i : i + k]) for i in range(len(toks) - k + 1)}


def text_similarity(a_shingles: set[str], b_shingles: set[str]) -> tuple[float, float]:
    """Return `(jaccard, containment)` where containment = `|A ∩ B| / min(|A|, |B|)`."""
    if not a_shingles or not b_shingles:
        return 0.0, 0.0
    inter = len(a_shingles & b_shingles)
    if inter == 0:
        return 0.0, 0.0
    union = len(a_shingles) + len(b_shingles) - inter
    return round(inter / union, 4), round(inter / min(len(a_shingles), len(b_shingles)), 4)


async def similar_tracks(
    s: AsyncSession,
    track_id: int,
    *,
    limit: int = 10,
    min_containment: float = 0.35,
) -> list[SimilarLyricTrack]:
    """Find library tracks whose lyrics closely match `track_id` (covers, remixes, translations/versions)."""
    src = await s.get(Lyrics, track_id)
    if src is None or src.kind == "none" or not src.search_text:
        return []
    src_tokens = word_tokens(src.search_text)
    if len(src_tokens) < MIN_WORDS_SIM:
        return []
    src_sh = shingles(src.search_text)

    rows = (await s.execute(
        select(Lyrics.track_id, Lyrics.search_text, Track.artist, Track.title, Track.album)
        .join(Track, Track.id == Lyrics.track_id)
        .where(Lyrics.track_id != track_id, Lyrics.kind != "none", Lyrics.search_text.is_not(None))
    )).all()

    hits: list[SimilarLyricTrack] = []
    for tid, stext, artist, title, album in rows:
        if not stext or len(stext) < 40:
            continue
        other_sh = shingles(stext)
        if len(other_sh) < 8:
            continue
        jac, cont = text_similarity(src_sh, other_sh)
        if cont < min_containment:
            continue
        kind = "same_lyrics" if cont >= 0.70 and jac >= 0.45 else "similar_lyrics"
        hits.append(SimilarLyricTrack(
            track_id=tid, artist=artist, title=title, album=album,
            jaccard=jac, containment=cont, kind=kind,
        ))
    hits.sort(key=lambda h: (h.containment, h.jaccard), reverse=True)
    return hits[:limit]


def _transcript_text(lines: list[dict[str, object]] | None) -> str:
    if not lines:
        return ""
    return "\n".join(str(ln.get("text") or "").strip() for ln in lines if isinstance(ln, dict) and ln.get("text"))


async def track_texts(s: AsyncSession, track_ids: set[int] | None = None) -> dict[int, str]:
    """Best available text per track: `Lyrics.search_text`, falling back to Whisper vocal transcript."""
    lq = select(Lyrics.track_id, Lyrics.search_text).where(Lyrics.kind != "none", Lyrics.search_text.is_not(None))
    if track_ids is not None:
        if not track_ids:
            return {}
        lq = lq.where(Lyrics.track_id.in_(track_ids))
    texts: dict[int, str] = {}
    for tid, stext in (await s.execute(lq)).all():
        if stext and stext.strip():
            texts[tid] = stext

    # Fill missing tracks from GPU Whisper transcripts on their main file.
    wq = (
        select(TrackAudioAnalysis.track_id, TrackAudioAnalysis.transcript_json)
        .join(TrackFile, TrackFile.uid == TrackAudioAnalysis.file_uid)
        .where(TrackFile.main.is_(True), TrackAudioAnalysis.transcript_json.is_not(None))
    )
    if track_ids is not None:
        missing = track_ids - set(texts)
        if not missing:
            return texts
        wq = wq.where(TrackAudioAnalysis.track_id.in_(missing))
    for tid, lines in (await s.execute(wq)).all():
        if tid in texts:
            continue
        if rendered := _transcript_text(lines):
            texts[tid] = rendered
    return texts


async def find_lyric_twin_pairs(
    s: AsyncSession,
    *,
    min_containment: float = 0.78,
    min_jaccard: float = 0.55,
    max_pairs: int = 200,
) -> list[tuple[int, int, float]]:
    """Fast O(N) inverted-index discovery of distinct library tracks sharing essentially the same lyrics
    (from `Lyrics` or Whisper vocal transcripts).

    Returns `(track_id_a, track_id_b, containment)` pairs (`a < b`).
    """
    texts = await track_texts(s)

    by_track: dict[int, set[str]] = {}
    posting: dict[str, list[int]] = defaultdict(list)
    for tid, stext in texts.items():
        if not stext or len(stext) < 80:
            continue
        toks = word_tokens(stext)
        if len(toks) < MIN_WORDS_TWINS:
            continue
        sh = {" ".join(toks[i : i + 3]) for i in range(len(toks) - 2)}
        if len(sh) < 15:
            continue
        by_track[tid] = sh
        # Index deterministic sample of shingles to keep inverted index tiny while guaranteeing overlap on high containment.
        for s_item in sh:
            if (hash(s_item) & 3) == 0:
                posting[s_item].append(tid)

    pair_hits: dict[tuple[int, int], int] = defaultdict(int)
    for tids in posting.values():
        if len(tids) < 2 or len(tids) > 40:
            continue
        for i in range(len(tids)):
            a = tids[i]
            for j in range(i + 1, len(tids)):
                b = tids[j]
                key = (a, b) if a < b else (b, a)
                pair_hits[key] += 1

    out: list[tuple[int, int, float]] = []
    for (a, b), rough in sorted(pair_hits.items(), key=lambda kv: kv[1], reverse=True):
        if rough < 3:
            break
        jac, cont = text_similarity(by_track[a], by_track[b])
        if cont >= min_containment and jac >= min_jaccard:
            out.append((a, b, cont))
            if len(out) >= max_pairs:
                break
    return out


async def fuzzy_search(s: AsyncSession, query: str, *, limit: int = 20) -> list[FuzzyLyricHit]:
    """Search library lyrics by approximate memory / partial words / misremembered lines."""
    q_tokens = [t for t in word_tokens(query) if len(t) >= 2]
    if not q_tokens:
        return []
    q_clean = " ".join(q_tokens)

    rows = (await s.execute(
        select(Lyrics.track_id, Lyrics.search_text, Lyrics.plain, Track.artist, Track.title, Track.album)
        .join(Track, Track.id == Lyrics.track_id)
        .where(Lyrics.kind != "none", Lyrics.search_text.is_not(None))
    )).all()

    q_set = set(q_tokens)
    q_bigrams = {f"{q_tokens[i]} {q_tokens[i + 1]}" for i in range(len(q_tokens) - 1)}
    scored: list[FuzzyLyricHit] = []
    for tid, stext, plain, artist, title, album in rows:
        if not stext:
            continue
        t_words = set(word_tokens(stext))
        overlap = len(q_set & t_words)
        if overlap == 0:
            continue
        word_frac = overlap / len(q_set)
        if len(q_set) >= 3 and word_frac < 0.45:
            continue
        # Score lines individually to pick the best snippet and reward contiguous phrase matches.
        raw_lines = [ln.strip() for ln in (plain or stext).splitlines() if ln.strip()]
        best_line = ""
        best_line_score = 0.0
        for ln in raw_lines[:200]:
            ln_clean = " ".join(word_tokens(ln))
            if not ln_clean:
                continue
            pr = fuzz.partial_ratio(q_clean, ln_clean) / 100.0
            if pr > best_line_score:
                best_line_score = pr
                best_line = ln
        bi_bonus = 0.0
        if q_bigrams:
            st_norm = " ".join(word_tokens(stext))
            bi_bonus = sum(1 for bg in q_bigrams if bg in st_norm) / len(q_bigrams)
        score = round(0.45 * word_frac + 0.40 * best_line_score + 0.15 * bi_bonus, 4)
        if score >= 0.42:
            scored.append(FuzzyLyricHit(
                track_id=tid, artist=artist, title=title, album=album,
                snippet=best_line[:180], score=score,
            ))
    scored.sort(key=lambda h: h.score, reverse=True)
    return scored[:limit]
