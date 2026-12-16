"""Lyric similarity, cover/duplicate detection by text, and fuzzy memory search over library lyrics."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import zlib
from collections import defaultdict
from dataclasses import dataclass
from functools import reduce

from rapidfuzz import fuzz
from sqlalchemy import any_, case, delete, exists, func, literal, literal_column, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import utcnow
from app.models.library import Track, TrackAudioAnalysis, TrackFile
from app.models.lyrics import LYRICS_SEARCH_TSV, Lyrics, TrackLyricSignature

_SIMPLE_CFG = literal_column("'simple'::regconfig")
_FUZZY_SQL_LIMIT = 200
_FUZZY_TRGM_LIMIT = 100

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)
MIN_WORDS_SIM = 15
MIN_WORDS_TWINS = 25
MIN_SHINGLES_TWINS = 15

# Deterministic 64-permutation MinHash over 3-word shingles split into 32 LSH bands of 2 hashes:
# P(collision | J >= 0.55) = 1 - (1 - 0.55^2)^32 = 99.999%, while exact shingle verification guarantees 0 FP.
_MH_PRIME = (1 << 61) - 1
_MH_NUM = 64
_MH_BANDS = 32
_MH_COEFFS: tuple[tuple[int, int], ...] = tuple(
    (
        (int.from_bytes(hashlib.sha256(f"mh-a-{i}".encode()).digest()[:8], "little") % (_MH_PRIME - 1)) + 1,
        int.from_bytes(hashlib.sha256(f"mh-b-{i}".encode()).digest()[:8], "little") % _MH_PRIME,
    )
    for i in range(_MH_NUM)
)


@dataclass(frozen=True)
class LyricSignatureData:
    source_hash: str
    word_count: int
    shingle_count: int
    minhash: list[int]
    bands: list[str]


def text_digest(text: str) -> str:
    return hashlib.md5(text.encode("utf-8", errors="ignore"), usedforsecurity=False).hexdigest()


def compute_signature(text: str) -> LyricSignatureData | None:
    """Compute a 64-int MinHash + 32 LSH band keys for `text`; None when too short for twin matching."""
    if not text or len(text) < 80:
        return None
    toks = word_tokens(text)
    if len(toks) < MIN_WORDS_TWINS:
        return None
    sh = {" ".join(toks[i : i + 3]) for i in range(len(toks) - 2)}
    if len(sh) < MIN_SHINGLES_TWINS:
        return None
    base_hashes = [zlib.crc32(item.encode("utf-8")) & 0xFFFFFFFF for item in sh]
    mh: list[int] = []
    for a, b in _MH_COEFFS:
        best = _MH_PRIME
        for hv in base_hashes:
            val = (a * hv + b) % _MH_PRIME
            if val < best:
                best = val
        mh.append(best)
    bands = [f"{bi}:{mh[2 * bi] & 0xFFFFFFFF:08x}_{mh[2 * bi + 1] & 0xFFFFFFFF:08x}" for bi in range(_MH_BANDS)]
    return LyricSignatureData(
        source_hash=text_digest(text),
        word_count=len(toks),
        shingle_count=len(sh),
        minhash=mh,
        bands=bands,
    )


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


def _score_similar_candidates(
    src_sh: set[str],
    rows: list[tuple[int, str | None, str, str, str | None]],
    *,
    min_containment: float,
    limit: int,
) -> list[SimilarLyricTrack]:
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


async def similar_tracks(
    s: AsyncSession,
    track_id: int,
    *,
    limit: int = 10,
    min_containment: float = 0.35,
) -> list[SimilarLyricTrack]:
    """Find library tracks whose lyrics closely match `track_id` (covers, remixes, translations/versions).

    Uses the GIN LSH band index on `track_lyric_signatures` for signed tracks and scans only the small set
    of unsigned/short (<25 words) tracks, falling back to a full off-loop scan if the source itself is short.
    """
    src = await s.get(Lyrics, track_id)
    if src is None or src.kind == "none" or not src.search_text:
        return []
    src_tokens = word_tokens(src.search_text)
    if len(src_tokens) < MIN_WORDS_SIM:
        return []
    src_sh = shingles(src.search_text)

    src_bands: list[str] | None = None
    if len(src_tokens) >= MIN_WORDS_TWINS and len(src_sh) >= MIN_SHINGLES_TWINS:
        sig_row = await s.get(TrackLyricSignature, track_id)
        if sig_row is not None and sig_row.source_hash == text_digest(src.search_text) and sig_row.bands:
            src_bands = list(sig_row.bands)
        elif (computed := compute_signature(src.search_text)) is not None:
            src_bands = computed.bands

    if src_bands:
        lsh_ids = list(await s.scalars(
            select(TrackLyricSignature.track_id)
            .where(
                TrackLyricSignature.track_id != track_id,
                TrackLyricSignature.bands.overlap(src_bands),
            )
            .limit(600)
        ))
        cand_map: dict[int, tuple[int, str | None, str, str, str | None]] = {}
        if lsh_ids:
            for row in (await s.execute(
                select(Lyrics.track_id, Lyrics.search_text, Track.artist, Track.title, Track.album)
                .join(Track, Track.id == Lyrics.track_id)
                .where(
                    Lyrics.track_id == any_(literal(lsh_ids)),
                    Lyrics.kind != "none",
                    Lyrics.search_text.is_not(None),
                )
            )).all():
                cand_map[int(row[0])] = (int(row[0]), row[1], row[2], row[3], row[4])
        unsigned_rows = (await s.execute(
            select(Lyrics.track_id, Lyrics.search_text, Track.artist, Track.title, Track.album)
            .join(Track, Track.id == Lyrics.track_id)
            .where(
                Lyrics.track_id != track_id,
                Lyrics.kind != "none",
                Lyrics.search_text.is_not(None),
                func.length(Lyrics.search_text) >= 40,
                ~exists(select(TrackLyricSignature.track_id).where(TrackLyricSignature.track_id == Lyrics.track_id)),
            )
        )).all()
        for row in unsigned_rows:
            tid = int(row[0])
            if tid not in cand_map:
                cand_map[tid] = (tid, row[1], row[2], row[3], row[4])
        rows = list(cand_map.values())
    else:
        raw_rows = (await s.execute(
            select(Lyrics.track_id, Lyrics.search_text, Track.artist, Track.title, Track.album)
            .join(Track, Track.id == Lyrics.track_id)
            .where(Lyrics.track_id != track_id, Lyrics.kind != "none", Lyrics.search_text.is_not(None))
        )).all()
        rows = [(int(r[0]), r[1], r[2], r[3], r[4]) for r in raw_rows]

    if len(rows) > 50:
        return await asyncio.to_thread(_score_similar_candidates, src_sh, rows, min_containment=min_containment, limit=limit)
    return _score_similar_candidates(src_sh, rows, min_containment=min_containment, limit=limit)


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
    else:
        wq = wq.where(
            ~select(Lyrics.track_id)
            .where(
                Lyrics.track_id == TrackAudioAnalysis.track_id,
                Lyrics.kind != "none",
                Lyrics.search_text.is_not(None),
            )
            .exists()
        )
    for tid, lines in (await s.execute(wq)).all():
        if tid in texts:
            continue
        if rendered := _transcript_text(lines):
            texts[tid] = rendered
    return texts


async def sync_signatures(s: AsyncSession, track_ids: set[int] | None = None) -> int:
    """Incrementally keep `track_lyric_signatures` in sync with `Lyrics` and Whisper transcripts."""
    if track_ids is not None:
        if not track_ids:
            return 0
        texts = await track_texts(s, track_ids)
        existing = dict((await s.execute(
            select(TrackLyricSignature.track_id, TrackLyricSignature.source_hash)
            .where(TrackLyricSignature.track_id.in_(track_ids))
        )).all())
        to_compute = [(tid, stext) for tid, stext in texts.items() if existing.get(tid) != text_digest(stext)]
        stale_ids = [tid for tid in existing if tid not in texts]
    else:
        # Fast SQL-side MD5 diff for `Lyrics` (avoids transferring ~30 MB of unchanged `search_text` every night).
        lyr_changed = (await s.execute(
            select(Lyrics.track_id, Lyrics.search_text)
            .outerjoin(TrackLyricSignature, TrackLyricSignature.track_id == Lyrics.track_id)
            .where(
                Lyrics.kind != "none",
                Lyrics.search_text.is_not(None),
                func.length(Lyrics.search_text) >= 80,
                TrackLyricSignature.track_id.is_(None)
                | (TrackLyricSignature.source_hash != func.md5(Lyrics.search_text)),
            )
        )).all()
        to_compute_map: dict[int, str] = {int(tid): stext for tid, stext in lyr_changed if stext and stext.strip()}

        # Whisper fallback tracks (only tracks without usable `Lyrics`).
        whisper_rows = (await s.execute(
            select(TrackAudioAnalysis.track_id, TrackAudioAnalysis.transcript_json, TrackLyricSignature.source_hash)
            .join(TrackFile, TrackFile.uid == TrackAudioAnalysis.file_uid)
            .outerjoin(TrackLyricSignature, TrackLyricSignature.track_id == TrackAudioAnalysis.track_id)
            .where(
                TrackFile.main.is_(True),
                TrackAudioAnalysis.transcript_json.is_not(None),
                ~select(Lyrics.track_id)
                .where(
                    Lyrics.track_id == TrackAudioAnalysis.track_id,
                    Lyrics.kind != "none",
                    Lyrics.search_text.is_not(None),
                )
                .exists(),
            )
        )).all()
        whisper_valid: set[int] = set()
        for tid, lines, prev_hash in whisper_rows:
            if rendered := _transcript_text(lines):
                tid_i = int(tid)
                whisper_valid.add(tid_i)
                if prev_hash != text_digest(rendered):
                    to_compute_map[tid_i] = rendered

        # Existing signatures whose track no longer has valid Lyrics or Whisper text.
        orphan_ids = list(await s.scalars(
            select(TrackLyricSignature.track_id).where(
                ~select(Lyrics.track_id)
                .where(
                    Lyrics.track_id == TrackLyricSignature.track_id,
                    Lyrics.kind != "none",
                    Lyrics.search_text.is_not(None),
                    func.length(Lyrics.search_text) >= 80,
                )
                .exists()
            )
        ))
        stale_ids = [int(tid) for tid in orphan_ids if int(tid) not in whisper_valid]
        existing = {int(tid): "" for tid in to_compute_map}
        to_compute = list(to_compute_map.items())

    if not to_compute and not stale_ids:
        return 0

    def _build(items: list[tuple[int, str]]) -> tuple[list[dict[str, object]], list[int]]:
        upserts: list[dict[str, object]] = []
        drop: list[int] = []
        now = utcnow()
        for tid, stext in items:
            sig = compute_signature(stext)
            if sig is None:
                if tid in existing:
                    drop.append(tid)
                continue
            upserts.append({
                "track_id": tid,
                "source_hash": sig.source_hash,
                "word_count": sig.word_count,
                "shingle_count": sig.shingle_count,
                "minhash": sig.minhash,
                "bands": sig.bands,
                "updated_at": now,
            })
        return upserts, drop

    if len(to_compute) > 20:
        upserts, short_drop = await asyncio.to_thread(_build, to_compute)
    else:
        upserts, short_drop = _build(to_compute)
    stale_ids.extend(short_drop)

    for start in range(0, len(stale_ids), 500):
        await s.execute(delete(TrackLyricSignature).where(TrackLyricSignature.track_id.in_(stale_ids[start : start + 500])))
    for start in range(0, len(upserts), 500):
        chunk = upserts[start : start + 500]
        stmt = insert(TrackLyricSignature).values(chunk)
        await s.execute(stmt.on_conflict_do_update(
            index_elements=[TrackLyricSignature.track_id],
            set_={
                "source_hash": stmt.excluded.source_hash,
                "word_count": stmt.excluded.word_count,
                "shingle_count": stmt.excluded.shingle_count,
                "minhash": stmt.excluded.minhash,
                "bands": stmt.excluded.bands,
                "updated_at": stmt.excluded.updated_at,
            },
        ))
    return len(upserts)


def _lsh_candidates(rows: list[tuple[int, list[str], int]]) -> list[tuple[int, int, int]]:
    posting: dict[str, list[int]] = defaultdict(list)
    for tid, bands, _sc in rows:
        for b in bands:
            posting[b].append(tid)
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
    ranked = [(a, b, hits) for (a, b), hits in pair_hits.items() if hits >= 2]
    ranked.sort(key=lambda item: item[2], reverse=True)
    return ranked


def _verify_pairs(
    candidates: list[tuple[int, int, int]],
    texts: dict[int, str],
    min_containment: float,
    min_jaccard: float,
    max_pairs: int,
) -> list[tuple[int, int, float]]:
    sh_cache: dict[int, set[str]] = {}

    def _sh(tid: int) -> set[str]:
        if tid not in sh_cache:
            toks = word_tokens(texts.get(tid, ""))
            sh_cache[tid] = {" ".join(toks[i : i + 3]) for i in range(len(toks) - 2)} if len(toks) >= MIN_WORDS_TWINS else set()
        return sh_cache[tid]

    out: list[tuple[int, int, float]] = []
    for a, b, _hits in candidates:
        sa, sb = _sh(a), _sh(b)
        if len(sa) < MIN_SHINGLES_TWINS or len(sb) < MIN_SHINGLES_TWINS:
            continue
        jac, cont = text_similarity(sa, sb)
        if cont >= min_containment and jac >= min_jaccard:
            out.append((a, b, cont))
            if len(out) >= max_pairs:
                break
    return out


async def find_lyric_twin_pairs(
    s: AsyncSession,
    *,
    min_containment: float = 0.78,
    min_jaccard: float = 0.55,
    max_pairs: int = 200,
    track_id: int | None = None,
    sync: bool = True,
) -> list[tuple[int, int, float]]:
    """Fast O(1)/incremental MinHash-LSH discovery of library tracks sharing essentially the same lyrics
    (from `Lyrics` or Whisper vocal transcripts), verified with exact 3-shingle containment & Jaccard.

    Returns `(track_id_a, track_id_b, containment)` pairs (`a < b`).
    """
    if track_id is not None:
        if sync:
            await sync_signatures(s, {track_id})
        sig = await s.get(TrackLyricSignature, track_id)
        if sig is None or not sig.bands:
            return []
        raw_peers = (await s.execute(
            select(TrackLyricSignature.track_id, TrackLyricSignature.bands).where(
                TrackLyricSignature.track_id != track_id,
                TrackLyricSignature.bands.overlap(sig.bands),
            ).limit(600)
        )).all()
        if not raw_peers:
            return []
        sig_band_set = set(sig.bands)
        scored_peers: list[tuple[int, int]] = []
        for pid, pbands in raw_peers:
            hits = len(sig_band_set.intersection(pbands or ()))
            if hits >= 2 or len(raw_peers) <= 80:
                scored_peers.append((int(pid), hits))
        if not scored_peers:
            return []
        scored_peers.sort(key=lambda item: item[1], reverse=True)
        top_peers = scored_peers[:80]
        texts = await track_texts(s, {track_id, *(p for p, _ in top_peers)})
        cands = [(min(track_id, p), max(track_id, p), hits) for p, hits in top_peers]
        return _verify_pairs(cands, texts, min_containment, min_jaccard, max_pairs)

    if sync:
        await sync_signatures(s)
    sig_rows: list[tuple[int, list[str], int]] = []
    last_tid = 0
    while True:
        chunk = (await s.execute(
            select(TrackLyricSignature.track_id, TrackLyricSignature.bands, TrackLyricSignature.shingle_count)
            .where(TrackLyricSignature.track_id > last_tid)
            .order_by(TrackLyricSignature.track_id)
            .limit(3000)
        )).all()
        if not chunk:
            break
        last_tid = int(chunk[-1][0])
        for tid, bands, sc in chunk:
            sig_rows.append((int(tid), list(bands), int(sc)))
        await asyncio.sleep(0)
    if not sig_rows:
        return []
    candidates = await asyncio.to_thread(_lsh_candidates, sig_rows)
    if not candidates:
        return []
    # Cap text loading to the top candidate pairs (exact check is fast and bounds memory).
    top_cands = candidates[: max(max_pairs * 8, 800)]
    needed = {tid for a, b, _ in top_cands for tid in (a, b)}
    texts = await track_texts(s, needed)
    return await asyncio.to_thread(_verify_pairs, top_cands, texts, min_containment, min_jaccard, max_pairs)


def _score_fuzzy_candidates(
    q_tokens: list[str],
    q_clean: str,
    rows: list[tuple[int, str | None, str | None, str, str, str | None]],
    *,
    limit: int,
    allow_typo_fallback: bool = False,
) -> list[FuzzyLyricHit]:
    q_set = set(q_tokens)
    q_bigrams = {f"{q_tokens[i]} {q_tokens[i + 1]}" for i in range(len(q_tokens) - 1)}
    scored: list[FuzzyLyricHit] = []
    for tid, stext, plain, artist, title, album in rows:
        if not stext:
            continue
        t_words = set(word_tokens(stext))
        overlap = len(q_set & t_words)
        if overlap == 0:
            if not allow_typo_fallback or not t_words:
                continue
            fuzzy_hits = 0.0
            for qt in q_set:
                best_tok = max((fuzz.ratio(qt, tw) / 100.0 for tw in t_words), default=0.0)
                if best_tok >= 0.75:
                    fuzzy_hits += best_tok
            if fuzzy_hits == 0.0:
                continue
            word_frac = fuzzy_hits / len(q_set)
        else:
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


async def fuzzy_search(s: AsyncSession, query: str, *, limit: int = 20) -> list[FuzzyLyricHit]:
    """Search library lyrics by approximate memory / partial words / misremembered lines.

    Uses tiered GIN `tsvector` (`simple`, `ё -> е`) queries — exact phrase first, then all-token AND, then
    partial-token overlap — to select up to 200 candidates in SQL without recomputing `to_tsvector()` in `ORDER BY`,
    with a `pg_trgm` fallback for short 1–2 word typo queries, then runs `rapidfuzz` line scoring off-loop.
    """
    q_tokens = [t for t in word_tokens(query) if len(t) >= 2]
    if not q_tokens:
        return []
    q_clean = " ".join(q_tokens)
    unique_tokens = list(dict.fromkeys(q_tokens))[:20]
    token_queries = [func.plainto_tsquery(_SIMPLE_CFG, tok) for tok in unique_tokens]
    min_overlap = math.ceil(len(unique_tokens) * 0.45) if len(unique_tokens) >= 3 else 1

    rows: list[tuple[int, str | None, str | None, str, str, str | None]] = []
    seen_ids: list[int] = []

    async def _fetch(tsq, *, max_rows: int) -> None:
        if max_rows <= 0:
            return
        stmt = (
            select(Lyrics.track_id, Lyrics.search_text, Lyrics.plain, Track.artist, Track.title, Track.album)
            .join(Track, Track.id == Lyrics.track_id)
            .where(
                Lyrics.kind != "none",
                Lyrics.search_text.is_not(None),
                LYRICS_SEARCH_TSV.op("@@")(tsq),
            )
        )
        if seen_ids:
            stmt = stmt.where(~(Lyrics.track_id == any_(literal(seen_ids))))
        stmt = stmt.limit(max_rows)
        for r in (await s.execute(stmt)).all():
            tid = int(r[0])
            seen_ids.append(tid)
            rows.append((tid, r[1], r[2], r[3], r[4], r[5]))

    # Tier 1: exact contiguous phrase matches first (never dropped by LIMIT 200 on common words).
    if len(q_tokens) >= 2:
        await _fetch(func.phraseto_tsquery(_SIMPLE_CFG, q_clean), max_rows=_FUZZY_SQL_LIMIT)

    # Tier 2: all unique tokens present (plainto_tsquery produces `t1 & t2 & ... & tn` directly via GIN).
    if len(rows) < _FUZZY_SQL_LIMIT:
        await _fetch(func.plainto_tsquery(_SIMPLE_CFG, " ".join(unique_tokens)), max_rows=_FUZZY_SQL_LIMIT - len(rows))

    # Tier 3: partial-token matches (handles typos/misremembered words in multi-word queries).
    if len(rows) < _FUZZY_SQL_LIMIT and len(token_queries) >= 2:
        rem = _FUZZY_SQL_LIMIT - len(rows)
        if len(token_queries) == 2:
            await _fetch(token_queries[0].op("||")(token_queries[1]), max_rows=rem)
        elif len(token_queries) == 3:
            pairs = [
                token_queries[i].op("&&")(token_queries[j])
                for i in range(3)
                for j in range(i + 1, 3)
            ]
            await _fetch(reduce(lambda a, b: a.op("||")(b), pairs), max_rows=rem)
        else:
            if len(token_queries) <= 5 and min_overlap == 2:
                pairs = [
                    token_queries[i].op("&&")(token_queries[j])
                    for i in range(len(token_queries))
                    for j in range(i + 1, len(token_queries))
                ]
                tsq = reduce(lambda a, b: a.op("||")(b), pairs)
            else:
                tsq = reduce(lambda a, b: a.op("||")(b), token_queries)
            cand_sub = (
                select(
                    Lyrics.track_id.label("track_id"),
                    Lyrics.search_text.label("search_text"),
                    Lyrics.plain.label("plain"),
                    Track.artist.label("artist"),
                    Track.title.label("title"),
                    Track.album.label("album"),
                    LYRICS_SEARCH_TSV.label("tsv"),
                )
                .join(Track, Track.id == Lyrics.track_id)
                .where(
                    Lyrics.kind != "none",
                    Lyrics.search_text.is_not(None),
                    LYRICS_SEARCH_TSV.op("@@")(tsq),
                )
            )
            if seen_ids:
                cand_sub = cand_sub.where(~(Lyrics.track_id == any_(literal(seen_ids))))
            sub = cand_sub.subquery()
            matched_expr = sum((case((sub.c.tsv.op("@@")(tq), 1), else_=0) for tq in token_queries), literal(0))
            stmt = (
                select(sub.c.track_id, sub.c.search_text, sub.c.plain, sub.c.artist, sub.c.title, sub.c.album)
                .where(matched_expr >= min_overlap)
                .order_by(matched_expr.desc(), sub.c.track_id)
                .limit(rem)
            )
            for r in (await s.execute(stmt)).all():
                tid = int(r[0])
                seen_ids.append(tid)
                rows.append((tid, r[1], r[2], r[3], r[4], r[5]))

    hits = (
        await asyncio.to_thread(_score_fuzzy_candidates, q_tokens, q_clean, rows, limit=limit)
        if rows
        else []
    )

    # Tier 4: short 1-2 word typo fallback via existing `pg_trgm` GIN index only when token matching yields 0 hits.
    if len(unique_tokens) <= 2 and not hits and len(q_clean) >= 3:
        trgm_stmt = (
            select(Lyrics.track_id, Lyrics.search_text, Lyrics.plain, Track.artist, Track.title, Track.album)
            .join(Track, Track.id == Lyrics.track_id)
            .where(
                Lyrics.kind != "none",
                Lyrics.search_text.is_not(None),
                literal(q_clean).op("<%")(Lyrics.search_text),
            )
        )
        if seen_ids:
            trgm_stmt = trgm_stmt.where(~(Lyrics.track_id == any_(literal(seen_ids))))
        trgm_stmt = trgm_stmt.order_by(
            func.word_similarity(q_clean, Lyrics.search_text).desc(),
            Lyrics.track_id,
        ).limit(_FUZZY_TRGM_LIMIT)
        trgm_raw = (await s.execute(trgm_stmt)).all()
        if trgm_raw:
            trgm_rows = [(int(r[0]), r[1], r[2], r[3], r[4], r[5]) for r in trgm_raw]
            extra = await asyncio.to_thread(
                _score_fuzzy_candidates, q_tokens, q_clean, trgm_rows, limit=limit, allow_typo_fallback=True,
            )
            if extra:
                by_tid = {h.track_id: h for h in hits}
                for h in extra:
                    by_tid.setdefault(h.track_id, h)
                hits = sorted(by_tid.values(), key=lambda h: h.score, reverse=True)[:limit]
    return hits
