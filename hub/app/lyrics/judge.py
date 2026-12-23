"""Decoupled lyrics clustering (`lyric_texts`), uncensored word grafting, and vocal timing judge (`lyric_timings`)."""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
import re
import statistics
from dataclasses import dataclass

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.lyrics import archive, clean, parse
from app.lyrics import vocal_math as vocal_match
from app.lyrics.providers import ORDER
from app.matching.search_keys import normalize_lyrics_search
from app.models.base import utcnow
from app.models.library import TrackAudioAnalysis
from app.models.lyrics import Lyrics, LyricsKind, LyricsSourceRead, LyricsVariant, LyricText, LyricTiming

EXTERNAL_SOURCES = frozenset(ORDER)
_TOKEN_RE = re.compile(r"[\w\*✱'\-\[\]()]+", re.UNICODE)
_ALNUM_RE = re.compile(r"\w+", re.UNICODE)
_STAR_MASK_RE = re.compile(r"[\*✱]")
_BLEEP_TOKEN_RE = re.compile(
    r"^(?:\[(?:цензура|censored|бип|beep|bleep)\]|\((?:цензура|censored|бип|beep|bleep)\)|\*+(?:цензура|censored|бип|beep|bleep)\*+|пи+(?:-и+)+)$",
    re.I,
)
_EDGE_PUNCT = "\"'«»„“”.,!?:;…—–"

HEALTHY_WORD_MAX_IQR_MS = 950
HEALTHY_SYNCED_MAX_IQR_MS = 1150
HEALTHY_MAX_OFFSET_MS = 18_000


@dataclass(frozen=True)
class WhisperWord:
    start_ms: int
    end_ms: int
    norm: str


@dataclass(frozen=True)
class TimingMetrics:
    offset_ms: int
    drift_iqr_ms: int | None
    anchored_lines: int


@dataclass(frozen=True)
class JudgedSelection:
    text: LyricText | None
    timing: LyricTiming | None
    kind: LyricsKind
    source: str | None
    lines_json: list[dict[str, object]] | None
    plain: str | None
    offset_ms: int
    vocal_match: float | None
    drift_iqr_ms: int | None
    stripped_ads: list[str]
    needs_gpu_mms_fa: bool
    reason: str


def is_masked_token(token: str) -> bool:
    core = token.strip(_EDGE_PUNCT)
    if not core:
        return False
    if _BLEEP_TOKEN_RE.match(core):
        return True
    if _STAR_MASK_RE.search(core):
        return bool(_ALNUM_RE.search(core)) or len(core) >= 2
    return False


def has_censor_masks(lines_text: list[str]) -> bool:
    for line in lines_text:
        for raw_tok in line.split():
            if is_masked_token(raw_tok):
                return True
    return False


def _norm_word(token: str) -> str:
    return "".join(_ALNUM_RE.findall(token.casefold().replace("ё", "е")))


def _mask_matches_clean(masked_tok: str, clean_tok: str) -> bool:
    m_core = masked_tok.strip(_EDGE_PUNCT).casefold().replace("ё", "е")
    c_core = _norm_word(clean_tok)
    if not c_core or len(c_core) < 2:
        return False
    if _BLEEP_TOKEN_RE.match(m_core):
        return True
    letters = [ch for ch in m_core if ch.isalnum()]
    if not letters:
        return len(c_core) >= 2
    if m_core[0].isalnum() and c_core[0] != m_core[0]:
        return False
    if m_core[-1].isalnum() and c_core[-1] != m_core[-1]:
        return False
    return abs(len(m_core) - len(c_core)) <= 2


def _unmask_tokens_against(tokens_a: list[str], tokens_b: list[str]) -> tuple[list[str], list[str]]:
    out_a = list(tokens_a)
    out_b = list(tokens_b)
    limit = min(len(out_a), len(out_b))
    for i in range(limit):
        a_masked = is_masked_token(out_a[i])
        b_masked = is_masked_token(out_b[i])
        if a_masked and not b_masked and _mask_matches_clean(out_a[i], out_b[i]):
            out_a[i] = _norm_word(out_b[i])
        elif b_masked and not a_masked and _mask_matches_clean(out_b[i], out_a[i]):
            out_b[i] = _norm_word(out_a[i])
    norm_a = [_norm_word(t) or "mask" for t in out_a if _norm_word(t) or is_masked_token(t)]
    norm_b = [_norm_word(t) or "mask" for t in out_b if _norm_word(t) or is_masked_token(t)]
    return norm_a, norm_b


def cluster_similarity(lines_a: list[str], lines_b: list[str]) -> float:
    """Similarity `0..100` between two cleaned texts, tolerating censor masks while separating cuts from full songs."""
    if not lines_a or not lines_b:
        return 0.0
    max_lines = max(len(lines_a), len(lines_b))
    if abs(len(lines_a) - len(lines_b)) > max(3, round(0.20 * max_lines)):
        return 0.0
    toks_a = [tok for ln in lines_a for tok in _TOKEN_RE.findall(ln)]
    toks_b = [tok for ln in lines_b for tok in _TOKEN_RE.findall(ln)]
    if not toks_a or not toks_b:
        return 0.0
    if len(lines_a) == len(lines_b):
        norm_a: list[str] = []
        norm_b: list[str] = []
        for la, lb in zip(lines_a, lines_b, strict=True):
            ua, ub = _unmask_tokens_against(_TOKEN_RE.findall(la), _TOKEN_RE.findall(lb))
            norm_a.extend(ua)
            norm_b.extend(ub)
    else:
        norm_a, norm_b = _unmask_tokens_against(toks_a, toks_b)
    return float(fuzz.ratio(" ".join(norm_a), " ".join(norm_b)))


def norm_hash_of(lines_text: list[str]) -> str:
    tokens: list[str] = []
    for ln in lines_text:
        for tok in _TOKEN_RE.findall(ln):
            if is_masked_token(tok):
                tokens.append("*")
            elif nw := _norm_word(tok):
                tokens.append(nw)
    return hashlib.sha256(" ".join(tokens).encode("utf-8")).hexdigest()[:32]


def graft_clean_words_onto_timing(
    lines_json: list[dict[str, object]],
    clean_lines: list[str],
) -> list[dict[str, object]]:
    """Replace masked tokens (`f***`, `б***`) inside timed `lines_json` with uncensored tokens from `clean_lines`."""
    if len(lines_json) != len(clean_lines):
        return lines_json
    out: list[dict[str, object]] = []
    for item, clean_line in zip(lines_json, clean_lines, strict=True):
        raw_text = str(item.get("text") or "")
        if not has_censor_masks([raw_text]) or has_censor_masks([clean_line]):
            out.append(item)
            continue
        timed_toks = raw_text.split()
        clean_toks = clean_line.split()
        if len(timed_toks) != len(clean_toks):
            out.append(item)
            continue
        cloned = copy.deepcopy(item)
        replaced_map: dict[int, str] = {}
        new_line_toks: list[str] = []
        for idx, (t_tok, c_tok) in enumerate(zip(timed_toks, clean_toks, strict=True)):
            if is_masked_token(t_tok) and not is_masked_token(c_tok) and _mask_matches_clean(t_tok, c_tok):
                new_line_toks.append(c_tok)
                replaced_map[idx] = c_tok
            else:
                new_line_toks.append(t_tok)
        if not replaced_map:
            out.append(item)
            continue
        cloned["text"] = " ".join(new_line_toks)
        words_raw = cloned.get("words")
        if isinstance(words_raw, list) and len(words_raw) == len(clean_toks):
            for idx, clean_word in replaced_map.items():
                w_obj = words_raw[idx]
                if isinstance(w_obj, dict):
                    old_w = str(w_obj.get("text") or "")
                    trailing = " " if old_w.endswith(" ") else ""
                    w_obj["text"] = f"{clean_word}{trailing}"
        out.append(cloned)
    return out


def extract_whisper_words(analysis: TrackAudioAnalysis | None) -> tuple[list[WhisperWord], list[str], float | None]:
    if analysis is None:
        return [], [], None
    vr = float(analysis.vocal_ratio) if analysis.vocal_ratio is not None else None
    if not isinstance(analysis.transcript_json, list):
        return [], [], vr
    words: list[WhisperWord] = []
    lines: list[str] = []
    for ln in analysis.transcript_json:
        if not isinstance(ln, dict):
            continue
        txt = str(ln.get("text") or "").strip()
        if not txt or vocal_match.is_hallucination_line(txt):
            continue
        lines.append(txt)
        raw_words = ln.get("words")
        if isinstance(raw_words, list) and raw_words:
            for w in raw_words:
                if not isinstance(w, dict):
                    continue
                nw = _norm_word(str(w.get("text") or ""))
                t_val = w.get("t")
                e_val = w.get("end")
                if nw and isinstance(t_val, (int, float)):
                    st = int(t_val)
                    en = int(e_val) if isinstance(e_val, (int, float)) else st + 240
                    words.append(WhisperWord(start_ms=st, end_ms=max(st + 60, en), norm=nw))
        else:
            raw_tl = ln.get("t")
            t_line = int(raw_tl) if isinstance(raw_tl, (int, float)) else 0
            toks = [_norm_word(t) for t in txt.split() if _norm_word(t)]
            for idx, nw in enumerate(toks):
                st = t_line + idx * 280
                words.append(WhisperWord(start_ms=st, end_ms=st + 240, norm=nw))
    return words, lines, vr


def evaluate_timing_against_whisper(
    lines_json: list[dict[str, object]] | None,
    whisper_words: list[WhisperWord],
) -> TimingMetrics:
    """Measure timing offset and internal drift IQR (ms) of `lines_json` against actual Whisper vocal word stamps."""
    if not lines_json or len(whisper_words) < 6:
        return TimingMetrics(offset_ms=0, drift_iqr_ms=None, anchored_lines=0)

    timed_tokens: list[tuple[int, int, str]] = []
    for li, ln in enumerate(lines_json):
        raw_lt = ln.get("t")
        line_t = int(raw_lt) if isinstance(raw_lt, (int, float)) else 0
        raw_nt = lines_json[li + 1].get("t") if li + 1 < len(lines_json) else None
        next_t = int(raw_nt) if isinstance(raw_nt, (int, float)) else line_t + 3000
        span_ms = max(400, min(6000, next_t - line_t))
        raw_words = ln.get("words")
        if isinstance(raw_words, list) and raw_words:
            for w in raw_words:
                if not isinstance(w, dict):
                    continue
                nw = _norm_word(str(w.get("text") or ""))
                wt = w.get("t")
                if nw and isinstance(wt, (int, float)):
                    timed_tokens.append((li, int(wt), nw))
        else:
            toks = [_norm_word(t) for t in str(ln.get("text") or "").split() if _norm_word(t)]
            step = span_ms / max(1, len(toks))
            for wi, nw in enumerate(toks):
                timed_tokens.append((li, round(line_t + wi * step), nw))

    if len(timed_tokens) < 4:
        return TimingMetrics(offset_ms=0, drift_iqr_ms=None, anchored_lines=0)

    t_norms = [x[2] for x in timed_tokens]
    w_norms = [w.norm for w in whisper_words]
    # When Whisper VAD dropped most of a repetitive electronic/phonk track, whole-song SequenceMatcher can jump across
    # repeated hooks; require at least 40% vocal token coverage before judging internal drift IQR.
    if len(w_norms) < max(8, round(0.40 * len(t_norms))):
        return TimingMetrics(offset_ms=0, drift_iqr_ms=None, anchored_lines=0)
    matcher = difflib.SequenceMatcher(a=t_norms, b=w_norms, autojunk=False)

    matched_tokens = 0
    line_deltas: dict[int, list[int]] = {}
    for block in matcher.get_matching_blocks():
        matched_tokens += block.size
        for k in range(block.size):
            li, t_ms, _ = timed_tokens[block.a + k]
            w_ms = whisper_words[block.b + k].start_ms
            # Positive offset_ms delays lyrics (atMs = ms - offsetMs), matching vocal_ms - lyric_t_ms.
            line_deltas.setdefault(li, []).append(w_ms - t_ms)

    if matched_tokens < max(6, round(0.35 * len(t_norms))):
        return TimingMetrics(offset_ms=0, drift_iqr_ms=None, anchored_lines=len(line_deltas))

    per_line = [round(statistics.median(ds)) for ds in line_deltas.values() if ds]
    if len(per_line) < 4:
        return TimingMetrics(offset_ms=0, drift_iqr_ms=None, anchored_lines=len(per_line))

    per_line_sorted = sorted(per_line)
    med = round(statistics.median(per_line_sorted))
    q25 = per_line_sorted[len(per_line_sorted) // 4]
    q75 = per_line_sorted[(3 * len(per_line_sorted)) // 4]
    iqr = int(q75 - q25)
    applied_offset = med if (200 <= abs(med) <= HEALTHY_MAX_OFFSET_MS and iqr <= HEALTHY_SYNCED_MAX_IQR_MS) else 0
    return TimingMetrics(offset_ms=applied_offset, drift_iqr_ms=iqr, anchored_lines=len(per_line))


def pick_preview_ms(lines_json: list[dict[str, object]] | None) -> int:
    """Choose a good singing timestamp (14s..75s into the track, 1.2s before line start) for 1-click ear audition."""
    if not lines_json:
        return 15_000
    candidates: list[int] = []
    for ln in lines_json:
        t_val = ln.get("t")
        txt = str(ln.get("text") or "").strip()
        if not isinstance(t_val, (int, float)) or len(txt.split()) < 3:
            continue
        t_ms = int(t_val)
        if 14_000 <= t_ms <= 75_000:
            return max(0, t_ms - 1200)
        if t_ms > 2000:
            candidates.append(t_ms)
    if candidates:
        pick = candidates[min(2, len(candidates) - 1)]
        return max(0, pick - 1200)
    return 0


def _score_text(text: LyricText, *, usable_whisper: bool, pinned_manual: bool) -> float:
    if pinned_manual and text.is_manual:
        return 100.0
    ext_count = sum(1 for src in (text.sources or []) if src in EXTERNAL_SOURCES)
    consensus_bonus = 0.06 * min(4, max(0, ext_count - 1))
    clean_bonus = 0.05 if not text.has_censor_masks else 0.0
    manual_bonus = 0.25 if text.is_manual else 0.0
    if usable_whisper and text.vocal_match is not None:
        return float(text.vocal_match) + consensus_bonus + clean_bonus + manual_bonus
    # When Whisper is unavailable/unusable (e.g. harsh metal or unanalyzed), rely on consensus + provider rank
    best_rank = min((ORDER.index(src) for src in (text.sources or []) if src in ORDER), default=len(ORDER))
    order_bonus = (len(ORDER) - best_rank) * 0.015
    return 0.40 + consensus_bonus + clean_bonus + manual_bonus + order_bonus


def _score_timing(timing: LyricTiming, *, has_whisper: bool) -> float:
    is_word = timing.kind == "word"
    base = 2.0 if is_word else 1.0
    if timing.has_duet_bg:
        base += 0.22
    if timing.source in ("mms_fa", "aligned"):
        # Frame-level CTC forced alignment directly on the isolated vocal stem is acoustic ground truth.
        return base + 0.38

    iqr = timing.drift_iqr_ms
    if has_whisper and iqr is not None:
        max_ok = HEALTHY_WORD_MAX_IQR_MS if is_word else HEALTHY_SYNCED_MAX_IQR_MS
        if iqr > max_ok * 2:
            return base - 2.5 - min(2.0, iqr / 10_000.0)
        if iqr > max_ok:
            return base - 1.2 - (iqr - max_ok) / 2000.0
        precision_bonus = max(0.0, (max_ok - iqr) / max_ok) * 0.45
        return base + precision_bonus
    return base


async def sync_track_layers(
    s: AsyncSession,
    track_id: int,
    *,
    file_uid: str | None = None,
) -> tuple[list[LyricText], list[LyricTiming], list[str]]:
    """Project all stored `LyricsVariant` and `LyricsSourceRead` rows of `track_id` into clean `LyricText` clusters
    and scored `LyricTiming` layers."""
    analysis = (
        await s.get(TrackAudioAnalysis, file_uid)
        if file_uid
        else await s.scalar(
            select(TrackAudioAnalysis)
            .where(TrackAudioAnalysis.track_id == track_id)
            .order_by(TrackAudioAnalysis.checked_at.desc())
            .limit(1)
        )
    )
    whisper_words, whisper_lines, vocal_ratio = extract_whisper_words(analysis)
    cleaned_w = vocal_match.strip_whisper_hallucinations(whisper_lines) if whisper_lines else []
    usable_whisper = bool(
        whisper_lines
        and (vocal_ratio is None or vocal_ratio >= 0.08)
        and vocal_match.is_whisper_usable(whisper_lines, cleaned=cleaned_w)
    )

    variants = list((await s.scalars(
        select(LyricsVariant).where(LyricsVariant.track_id == track_id).order_by(LyricsVariant.id.asc())
    )).all())
    reads = list((await s.scalars(
        select(LyricsSourceRead).where(LyricsSourceRead.track_id == track_id)
    )).all())
    existing_texts = list((await s.scalars(
        select(LyricText).where(LyricText.track_id == track_id).order_by(LyricText.id.asc())
    )).all())
    existing_timings = list((await s.scalars(
        select(LyricTiming).where(LyricTiming.track_id == track_id).order_by(LyricTiming.id.asc())
    )).all())

    all_stripped: list[str] = []
    variant_text: dict[int, tuple[LyricsVariant, clean.CleanedLyrics, LyricText]] = {}
    variant_to_layer: dict[int, tuple[LyricText, LyricTiming | None]] = {}

    has_non_whisper = any(v.source not in ("whisper", "instrumental") and v.kind != "none" for v in variants)
    has_provider_text = any(
        v.source not in ("whisper", "instrumental", "aligned") and v.kind != "none" for v in variants
    )
    aligned_variants: list[tuple[LyricsVariant, clean.CleanedLyrics]] = []

    # Pass 1: cluster and upgrade canonical LyricText rows from real text sources (uncensoring masks before timings)
    for v in variants:
        if v.kind == "none" or v.source == "instrumental":
            continue
        if v.source == "whisper" and has_non_whisper:
            continue
        raw_lines = v.lines_json if isinstance(v.lines_json, list) else None
        cleaned = clean.clean_lyrics_payload(raw_lines, v.plain)
        if not cleaned.lines_text:
            continue
        for ad in cleaned.stripped_ads:
            if ad not in all_stripped:
                all_stripped.append(ad)
        if v.source == "aligned" and has_provider_text:
            aligned_variants.append((v, cleaned))
            continue

        nhash = norm_hash_of(cleaned.lines_text)
        matched_text: LyricText | None = next((t for t in existing_texts if t.norm_hash == nhash), None)
        if matched_text is None:
            best_sim = 0.0
            for cand in existing_texts:
                sim = cluster_similarity(cleaned.lines_text, cand.lines_text)
                if sim >= 92.5 and sim > best_sim:
                    best_sim = sim
                    matched_text = cand

        v_masked = has_censor_masks(cleaned.lines_text)
        now = utcnow()
        if matched_text is None:
            matched_text = LyricText(
                track_id=track_id,
                norm_hash=nhash,
                lines_text=cleaned.lines_text,
                stripped_ads=list(cleaned.stripped_ads),
                sources=[v.source],
                is_manual=(v.source == archive.MANUAL_SOURCE),
                has_censor_masks=v_masked,
                created_at=now,
                updated_at=now,
            )
            s.add(matched_text)
            await s.flush()
            existing_texts.append(matched_text)
        else:
            srcs = list(matched_text.sources or [])
            if v.source not in srcs:
                srcs.append(v.source)
                matched_text.sources = srcs
            if v.source == archive.MANUAL_SOURCE:
                matched_text.is_manual = True
                matched_text.lines_text = cleaned.lines_text
                matched_text.has_censor_masks = v_masked
            elif matched_text.has_censor_masks and not v_masked:
                matched_text.lines_text = cleaned.lines_text
                matched_text.has_censor_masks = False
            if cleaned.stripped_ads:
                merged_ads = list(matched_text.stripped_ads or [])
                for ad in cleaned.stripped_ads:
                    if ad not in merged_ads:
                        merged_ads.append(ad)
                matched_text.stripped_ads = merged_ads
            matched_text.updated_at = now
        variant_text[v.id] = (v, cleaned, matched_text)

    # Bind derived `aligned` (MMS_FA) variants as timing layers onto their matching canonical LyricText cluster
    for v, cleaned in aligned_variants:
        nhash = norm_hash_of(cleaned.lines_text)
        matched_text = next((t for t in existing_texts if t.norm_hash == nhash), None)
        if matched_text is None:
            best_sim = 0.0
            for cand in existing_texts:
                sim = cluster_similarity(cleaned.lines_text, cand.lines_text)
                if sim >= 92.5 and sim > best_sim:
                    best_sim = sim
                    matched_text = cand
        if matched_text is not None:
            variant_text[v.id] = (v, cleaned, matched_text)

    # Refresh any pre-existing LyricTiming rows whose parent LyricText just got uncensored
    for tm in list(existing_timings):
        parent_lt = next((lt for lt in existing_texts if lt.id == tm.text_id), None)
        if parent_lt is None:
            continue
        grafted_existing = graft_clean_words_onto_timing(tm.lines_json, parent_lt.lines_text)
        if grafted_existing != tm.lines_json:
            new_digest = hashlib.sha256(
                json.dumps(grafted_existing, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            clash = next(
                (o for o in existing_timings if o.id != tm.id and o.text_id == tm.text_id and o.source == tm.source and o.digest == new_digest),
                None,
            )
            if clash is not None:
                await s.delete(tm)
                existing_timings.remove(tm)
            else:
                tm.lines_json = grafted_existing
                tm.digest = new_digest
    await s.flush()

    # Pass 2: attach deduplicated LyricTiming rows against finalized uncensored LyricText clusters
    now = utcnow()
    for v_id, (v, cleaned, matched_text) in variant_text.items():
        timing_row: LyricTiming | None = None
        if cleaned.lines_json and v.kind in ("word", "synced"):
            grafted = graft_clean_words_onto_timing(cleaned.lines_json, matched_text.lines_text)
            t_source = "mms_fa" if v.source == "aligned" else v.source
            digest = hashlib.sha256(
                json.dumps(grafted, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            timing_row = next(
                (tm for tm in existing_timings if tm.text_id == matched_text.id and tm.source == t_source and tm.digest == digest),
                None,
            )
            has_duet = any(bool(ln.get("opposite") or ln.get("bg")) for ln in grafted)
            t_kind: LyricsKind = "word" if any(ln.get("words") for ln in grafted) else "synced"
            if timing_row is None:
                timing_row = LyricTiming(
                    track_id=track_id,
                    text_id=matched_text.id,
                    source=t_source,
                    file_uid=file_uid if t_source == "mms_fa" else None,
                    kind=t_kind,
                    digest=digest,
                    lines_json=grafted,
                    has_duet_bg=has_duet,
                    created_at=now,
                )
                s.add(timing_row)
                await s.flush()
                existing_timings.append(timing_row)

        variant_to_layer[v_id] = (matched_text, timing_row)

    for rd in reads:
        if rd.variant_id and rd.variant_id in variant_to_layer:
            lt, ltm = variant_to_layer[rd.variant_id]
            rd.text_id = lt.id
            rd.timing_id = ltm.id if ltm else None

    # Score every canonical text and timing layer against vocal ground truth
    for lt in existing_texts:
        if usable_whisper:
            sim_val, _ = vocal_match.vocal_lyrics_similarity(lt.lines_text, whisper_lines, cleaned_w=cleaned_w)
            lt.vocal_match = sim_val
        for tm in [x for x in existing_timings if x.text_id == lt.id]:
            grafted = graft_clean_words_onto_timing(tm.lines_json, lt.lines_text)
            if grafted != tm.lines_json:
                tm.lines_json = grafted
            if tm.source == "mms_fa":
                tm.offset_ms = 0
                tm.drift_iqr_ms = 0
                tm.anchored_lines = len(tm.lines_json)
            else:
                metrics = evaluate_timing_against_whisper(tm.lines_json, whisper_words)
                tm.offset_ms = metrics.offset_ms
                tm.drift_iqr_ms = metrics.drift_iqr_ms
                tm.anchored_lines = metrics.anchored_lines
            tm.score = round(_score_timing(tm, has_whisper=bool(whisper_words)), 4)

    await s.flush()
    return existing_texts, existing_timings, all_stripped


async def judge_track(
    s: AsyncSession,
    track_id: int,
    *,
    file_uid: str | None = None,
    respect_text_pin: bool = True,
) -> JudgedSelection:
    """Run the decoupled Vocal Judge on `track_id` and return the winning `(LyricText, LyricTiming)` pair."""
    lyr = await s.get(Lyrics, track_id)
    pinned_manual = bool(respect_text_pin and lyr is not None and (lyr.text_pinned or lyr.source == archive.MANUAL_SOURCE))

    texts, timings, all_stripped = await sync_track_layers(s, track_id, file_uid=file_uid)
    if not texts:
        return JudgedSelection(
            text=None,
            timing=None,
            kind="none",
            source=lyr.source if lyr else None,
            lines_json=None,
            plain=None,
            offset_ms=0,
            vocal_match=None,
            drift_iqr_ms=None,
            stripped_ads=all_stripped,
            needs_gpu_mms_fa=False,
            reason="Текст не найден ни в одном источнике",
        )

    analysis = (
        await s.get(TrackAudioAnalysis, file_uid)
        if file_uid
        else await s.scalar(
            select(TrackAudioAnalysis)
            .where(TrackAudioAnalysis.track_id == track_id)
            .order_by(TrackAudioAnalysis.checked_at.desc())
            .limit(1)
        )
    )
    whisper_words, whisper_lines, vocal_ratio = extract_whisper_words(analysis)
    cleaned_w = vocal_match.strip_whisper_hallucinations(whisper_lines) if whisper_lines else []
    usable_whisper = bool(
        whisper_lines
        and (vocal_ratio is None or vocal_ratio >= 0.08)
        and vocal_match.is_whisper_usable(whisper_lines, cleaned=cleaned_w)
    )

    ranked_texts = sorted(
        texts,
        key=lambda t: _score_text(t, usable_whisper=usable_whisper, pinned_manual=pinned_manual),
        reverse=True,
    )
    win_text = ranked_texts[0]

    cand_timings = [tm for tm in timings if tm.text_id == win_text.id]
    healthy_timings = [
        tm
        for tm in cand_timings
        if tm.source == "mms_fa"
        or not whisper_words
        or tm.drift_iqr_ms is None
        or tm.drift_iqr_ms <= (HEALTHY_WORD_MAX_IQR_MS if tm.kind == "word" else HEALTHY_SYNCED_MAX_IQR_MS)
    ]
    # Never downgrade a track that already has timed lines to untimed plain text; keep the least-drifted layer
    # while flagging `needs_gpu_mms_fa = True` so GPU forced alignment builds crisp word-level timestamps.
    win_timing = (
        max(healthy_timings, key=lambda tm: tm.score)
        if healthy_timings
        else max(cand_timings, key=lambda tm: tm.score)
        if cand_timings
        else None
    )

    has_healthy_word = any(tm.kind == "word" for tm in healthy_timings)
    needs_mms = not has_healthy_word and (vocal_ratio is None or vocal_ratio >= 0.05)

    ext_sources = [src for src in (win_text.sources or []) if src in EXTERNAL_SOURCES]
    src_note = (
        "ручной текст"
        if win_text.is_manual
        else f"консенсус {len(ext_sources)} серв."
        if len(ext_sources) >= 2
        else (ext_sources[0] if ext_sources else "аудио")
    )
    match_note = f", голос {round(win_text.vocal_match * 100)}%" if win_text.vocal_match is not None else ""

    if win_timing is not None:
        iqr_note = f", разброс ±{win_timing.drift_iqr_ms} мс" if win_timing.drift_iqr_ms is not None else ""
        t_label = "ИИ MMS_FA" if win_timing.source == "mms_fa" else win_timing.source
        reason = f"Слова: {src_note}{match_note} · Караоке: {t_label} ({win_timing.kind}{iqr_note})"
        return JudgedSelection(
            text=win_text,
            timing=win_timing,
            kind=win_timing.kind,
            source="aligned" if win_timing.source == "mms_fa" else win_timing.source,
            lines_json=win_timing.lines_json,
            plain="\n".join(win_text.lines_text),
            offset_ms=win_timing.offset_ms,
            vocal_match=win_text.vocal_match,
            drift_iqr_ms=win_timing.drift_iqr_ms,
            stripped_ads=list(win_text.stripped_ads or all_stripped),
            needs_gpu_mms_fa=needs_mms,
            reason=reason,
        )

    plain_str = "\n".join(win_text.lines_text)
    primary_src = archive.MANUAL_SOURCE if win_text.is_manual else (ext_sources[0] if ext_sources else "genius")
    return JudgedSelection(
        text=win_text,
        timing=None,
        kind="plain" if plain_str else "none",
        source=primary_src,
        lines_json=None,
        plain=plain_str or None,
        offset_ms=0,
        vocal_match=win_text.vocal_match,
        drift_iqr_ms=None,
        stripped_ads=list(win_text.stripped_ads or all_stripped),
        needs_gpu_mms_fa=needs_mms,
        reason=f"Слова: {src_note}{match_note} · ждёт пословной разметки MMS_FA",
    )


async def apply_selection_to_row(s: AsyncSession, row: Lyrics, sel: JudgedSelection) -> LyricsVariant | None:
    """Materialize a winning `JudgedSelection` onto `Lyrics` and ensure `variant_id` matches its exact lines."""
    if sel.kind == "none" or (not sel.lines_json and not sel.plain):
        archive.activate(row, None, empty_source=sel.source)
        row.text_id = None
        row.timing_id = None
        row.offset_ms = 0
        return None
    variant = await archive.keep(
        s,
        row.track_id,
        sel.source or archive.HUB_SOURCE,
        sel.kind,
        sel.lines_json,
        None if sel.lines_json else sel.plain,
    )
    archive.activate(row, variant)
    row.text_id = sel.text.id if sel.text else None
    row.timing_id = sel.timing.id if sel.timing else None
    row.offset_ms = sel.offset_ms
    full_text = parse.plain_of(row.lines_json, row.plain)
    row.search_text = normalize_lyrics_search(full_text) if full_text else None
    return variant
