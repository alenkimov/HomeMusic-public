"""Decoupled lyrics clustering (`lyric_texts`), uncensored word grafting, and vocal timing judge (`lyric_timings`)."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.lyrics import archive, clean, parse
from app.lyrics import vocal_math as vocal_match
from app.lyrics.providers import LEGACY_TITLES, ORDER
from app.lyrics.timing_eval import (
    HEALTHY_MAX_OFFSET_MS,
    HEALTHY_SYNCED_MAX_IQR_MS,
    HEALTHY_WORD_MAX_IQR_MS,
    MAX_SINGLE_WORD_MS,
    TimingMetrics,
    WhisperWord,
    clamp_runaway_word_ends,
    evaluate_timing_against_whisper,
    extract_whisper_words,
    is_unsplit_cjk_word_timing,
    pick_preview_ms,
)
from app.lyrics.timing_eval import (
    norm_word as _norm_word,
)
from app.lyrics.uncensor import (
    cluster_similarity,
    graft_clean_words_onto_timing,
    has_censor_masks,
    is_masked_token,
    norm_hash_of,
    uncensor_text_lines,
)
from app.matching.search_keys import normalize_lyrics_search
from app.models.base import utcnow
from app.models.library import Track, TrackAudioAnalysis
from app.models.lyrics import Lyrics, LyricsKind, LyricsSourceRead, LyricsVariant, LyricText, LyricTiming

__all__ = [
    "HEALTHY_MAX_OFFSET_MS",
    "HEALTHY_SYNCED_MAX_IQR_MS",
    "HEALTHY_WORD_MAX_IQR_MS",
    "MAX_SINGLE_WORD_MS",
    "JudgedSelection",
    "TimingMetrics",
    "WhisperWord",
    "apply_selection_to_row",
    "clamp_runaway_word_ends",
    "cluster_similarity",
    "evaluate_timing_against_whisper",
    "extract_whisper_words",
    "graft_clean_words_onto_timing",
    "has_censor_masks",
    "is_masked_token",
    "is_unsplit_cjk_word_timing",
    "judge_track",
    "norm_hash_of",
    "pick_preview_ms",
    "sync_track_layers",
]

EXTERNAL_SOURCES = frozenset(ORDER) | frozenset(LEGACY_TITLES)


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


def _score_text(text: LyricText, *, usable_whisper: bool, pinned_manual: bool) -> float:
    if pinned_manual and text.is_manual:
        return 100.0
    ext_count = sum(1 for src in (text.sources or []) if src in EXTERNAL_SOURCES)
    consensus_bonus = 0.06 * min(4, max(0, ext_count - 1))
    clean_bonus = 0.05 if not text.has_censor_masks else 0.0
    manual_bonus = 0.25 if text.is_manual else 0.0
    if usable_whisper and text.vocal_match is not None:
        return float(text.vocal_match) + consensus_bonus + clean_bonus + manual_bonus
    best_rank = min((ORDER.index(src) for src in (text.sources or []) if src in ORDER), default=len(ORDER))
    order_bonus = (len(ORDER) - best_rank) * 0.015
    return 0.40 + consensus_bonus + clean_bonus + manual_bonus + order_bonus


def _mms_peer_divergence_ms(
    mms_lines: list[dict[str, object]],
    peer_timings: list[LyricTiming],
    *,
    require_verified_peer: bool = False,
) -> int | None:
    """Detect when unguided CTC `mms_fa` mis-latched onto vocal-sample chops or drifted across choruses vs external peers."""
    if not mms_lines or not peer_timings:
        return None
    mms_entries = [
        (_norm_word(str(ln.get("text") or "")), int(raw_t))
        for ln in mms_lines
        if isinstance((raw_t := ln.get("t")), (int, float)) and len(_norm_word(str(ln.get("text") or ""))) >= 4
    ]
    if len(mms_entries) < 4:
        return None

    trusted_peers = [
        p for p in peer_timings
        if p.source != "mms_fa" and (p.drift_iqr_ms is None or p.drift_iqr_ms <= HEALTHY_SYNCED_MAX_IQR_MS)
    ]
    verified_peers = [p for p in trusted_peers if p.drift_iqr_ms is not None and p.drift_iqr_ms <= 500]
    pool = verified_peers if (require_verified_peer or verified_peers) else trusted_peers
    if not pool:
        return None

    mms_keys = [k for k, _ in mms_entries]
    peer_checks: list[int] = []
    for peer in pool:
        p_off = peer.offset_ms
        peer_entries = [
            (_norm_word(str(ln.get("text") or "")), int(raw_t) + p_off)
            for ln in peer.lines_json
            if isinstance((raw_t := ln.get("t")), (int, float)) and len(_norm_word(str(ln.get("text") or ""))) >= 4
        ]
        if len(peer_entries) < 4:
            continue
        matcher = difflib.SequenceMatcher(a=mms_keys, b=[k for k, _ in peer_entries], autojunk=False)
        signed = [
            mms_entries[block.a + k][1] - peer_entries[block.b + k][1]
            for block in matcher.get_matching_blocks()
            for k in range(block.size)
        ]
        if len(signed) >= 4:
            deltas = sorted(abs(d) for d in signed)
            worst_metric = int(deltas[(3 * len(deltas)) // 4])
            if peer in verified_peers and len(signed) >= 8:
                med_shift = sorted(signed)[len(signed) // 2]
                centered = sorted(abs(d - med_shift) for d in signed)
                if centered[-3] > 3200:
                    worst_metric = max(worst_metric, int(centered[-3]))
            peer_checks.append(worst_metric)
    return min(peer_checks) if peer_checks else None


def _score_timing(timing: LyricTiming) -> float:
    is_word = timing.kind == "word"
    base = 2.0 if is_word else 1.0
    if timing.has_duet_bg:
        base += 0.22
    if is_word and timing.source in ("lrcred", "lyricsplus", "spicylyrics"):
        base += 0.02
    if has_censor_masks([str(ln.get("text") or "") for ln in timing.lines_json]):
        base -= 0.35

    iqr = timing.drift_iqr_ms
    if iqr is not None:
        max_ok = HEALTHY_WORD_MAX_IQR_MS if is_word else HEALTHY_SYNCED_MAX_IQR_MS
        if iqr > max_ok * 2:
            return base - 2.5 - min(2.0, iqr / 10_000.0)
        if iqr > max_ok:
            return base - 1.2 - (iqr - max_ok) / 2000.0
        precision_bonus = max(0.0, (max_ok - iqr) / max_ok) * 0.45
        mms_tie = 0.03 if (timing.source in ("mms_fa", "aligned") and iqr <= 220) else 0.0
        return base + precision_bonus + mms_tie
    if timing.source in ("mms_fa", "aligned"):
        return base + 0.04
    return base


_UNSUNG_META_RE = re.compile(r"[:：/@©℗]|\(c\)|\b(?:prod|lyrics|by)\b", re.I)


def _line_norm(line: str) -> str:
    return " ".join(_norm_word(tok) for tok in line.split() if _norm_word(tok))


def _looks_like_edge_meta(line: str) -> bool:
    s_line = line.strip()
    return bool(s_line) and len(s_line) <= 90 and (
        s_line.endswith((":", "：")) or any(ch in s_line for ch in ("/", "©", "℗", "@"))
    )


def _drop_cleaned_edge(cleaned: clean.CleanedLyrics, *, leading: bool) -> tuple[clean.CleanedLyrics, str | None]:
    if not cleaned.lines_text:
        return cleaned, None
    dropped = cleaned.lines_text[0] if leading else cleaned.lines_text[-1]
    new_texts = cleaned.lines_text[1:] if leading else cleaned.lines_text[:-1]
    new_json: list[dict[str, object]] | None = None
    if cleaned.lines_json:
        kept_json = list(cleaned.lines_json)
        indices = range(len(kept_json)) if leading else range(len(kept_json) - 1, -1, -1)
        for idx in indices:
            if str(kept_json[idx].get("text") or "").strip():
                kept_json.pop(idx)
                break
        new_json = kept_json or None
    new_plain = "\n".join(new_texts) if new_texts else None
    return (
        clean.CleanedLyrics(
            lines_json=new_json,
            plain=new_plain,
            lines_text=new_texts,
            stripped_ads=cleaned.stripped_ads,
        ),
        dropped,
    )


def scrub_peer_consensus_edges(
    items: list[tuple[int, str, clean.CleanedLyrics, list[str]]],
) -> list[tuple[int, str, clean.CleanedLyrics, list[str]]]:
    """Strip 1 extra leading/trailing metadata line absent from `>= 2` peer external variants (`sim >= 92.5`)."""
    ext_items = [(vid, src, cl) for vid, src, cl, _ in items if src in EXTERNAL_SOURCES]
    if len(ext_items) < 2:
        return items

    out: list[tuple[int, str, clean.CleanedLyrics, list[str]]] = []
    for vid, src, cl, v_stripped in items:
        if src not in EXTERNAL_SOURCES or len(cl.lines_text) < 4:
            out.append((vid, src, cl, v_stripped))
            continue
        cur_cl = cl
        cur_stripped = list(v_stripped)

        if len(cur_cl.lines_text) >= 4 and _looks_like_edge_meta(cur_cl.lines_text[0]):
            lead_norm = _line_norm(cur_cl.lines_text[0])
            body = cur_cl.lines_text[1:]
            peer_sources = {
                psrc
                for pvid, psrc, pcl in ext_items
                if pvid != vid
                and psrc != src
                and not any(_line_norm(pl) == lead_norm for pl in pcl.lines_text[:2])
                and cluster_similarity(body, pcl.lines_text) >= 92.5
            }
            if len(peer_sources) >= 2:
                cur_cl, dropped = _drop_cleaned_edge(cur_cl, leading=True)
                if dropped and dropped not in cur_stripped:
                    cur_stripped.append(dropped)

        if len(cur_cl.lines_text) >= 4 and _looks_like_edge_meta(cur_cl.lines_text[-1]):
            tail_norm = _line_norm(cur_cl.lines_text[-1])
            body = cur_cl.lines_text[:-1]
            peer_sources = {
                psrc
                for pvid, psrc, pcl in ext_items
                if pvid != vid
                and psrc != src
                and not any(_line_norm(pl) == tail_norm for pl in pcl.lines_text[-2:])
                and cluster_similarity(body, pcl.lines_text) >= 92.5
            }
            if len(peer_sources) >= 2:
                cur_cl, dropped = _drop_cleaned_edge(cur_cl, leading=False)
                if dropped and dropped not in cur_stripped:
                    cur_stripped.append(dropped)

        out.append((vid, src, cur_cl, cur_stripped))
    return out


def _first_line_end_ms(lines_json: list[dict[str, object]]) -> int | None:
    first = lines_json[0]
    raw_end = first.get("end")
    if isinstance(raw_end, (int, float)):
        return int(raw_end)
    raw_words = first.get("words")
    if isinstance(raw_words, list) and raw_words:
        word_ends = [
            int(val)
            for w in raw_words
            if isinstance(w, dict) and isinstance((val := w.get("end")), (int, float))
        ]
        if word_ends:
            return max(word_ends)
    if len(lines_json) >= 2 and isinstance((next_t := lines_json[1].get("t")), (int, float)):
        return int(next_t)
    return None


def scrub_unsung_prevocal_edge(
    cleaned: clean.CleanedLyrics,
    whisper_words: list[WhisperWord],
) -> tuple[clean.CleanedLyrics, str | None]:
    """Strip pre-vocal metadata line ending strictly before `whisper_words[0].start_ms - 700` with 0 vocal overlap."""
    if len(whisper_words) < 8 or not cleaned.lines_json or len(cleaned.lines_text) < 3:
        return cleaned, None
    first_txt = cleaned.lines_text[0].strip()
    if not first_txt or not _UNSUNG_META_RE.search(first_txt):
        return cleaned, None
    end_ms = _first_line_end_ms(cleaned.lines_json)
    if end_ms is None or end_ms >= whisper_words[0].start_ms - 700:
        return cleaned, None
    first_norm = _line_norm(first_txt)
    if first_norm and any(_line_norm(ln) == first_norm for ln in cleaned.lines_text[1:]):
        return cleaned, None
    quarter = whisper_words[: max(1, len(whisper_words) // 4)]
    whisper_q = {w.norm for w in quarter if len(w.norm) >= 3}
    line_words = {nw for tok in first_txt.split() if len(nw := _norm_word(tok)) >= 3}
    if line_words & whisper_q:
        return cleaned, None
    return _drop_cleaned_edge(cleaned, leading=True)


async def _merge_lyric_texts(
    s: AsyncSession,
    lt: LyricText,
    target: LyricText,
    existing_texts: list[LyricText],
    existing_timings: list[LyricTiming],
    variant_text: dict[int, tuple[LyricsVariant, clean.CleanedLyrics, LyricText]] | None = None,
    reads: list[LyricsSourceRead] | None = None,
) -> None:
    merged_srcs = list(target.sources or [])
    for src in lt.sources or []:
        if src not in merged_srcs:
            merged_srcs.append(src)
    target.sources = merged_srcs

    merged_ads = list(target.stripped_ads or [])
    for ad in lt.stripped_ads or []:
        if ad not in merged_ads:
            merged_ads.append(ad)
    target.stripped_ads = merged_ads
    if lt.is_manual:
        target.is_manual = True
    target.updated_at = utcnow()

    for tm in [x for x in existing_timings if x.text_id == lt.id]:
        tm_clash = next(
            (
                o
                for o in existing_timings
                if o.id != tm.id and o.text_id == target.id and o.source == tm.source and o.digest == tm.digest
            ),
            None,
        )
        if tm_clash is not None:
            lyr_row = await s.get(Lyrics, lt.track_id)
            if lyr_row is not None and lyr_row.timing_id == tm.id:
                lyr_row.timing_id = tm_clash.id
            if reads is not None:
                for rd in reads:
                    if rd.timing_id == tm.id:
                        rd.timing_id = tm_clash.id
            await s.execute(update(Lyrics).where(Lyrics.timing_id == tm.id).values(timing_id=tm_clash.id))
            await s.execute(update(LyricsSourceRead).where(LyricsSourceRead.timing_id == tm.id).values(timing_id=tm_clash.id))
            await s.delete(tm)
            existing_timings.remove(tm)
        else:
            tm.text_id = target.id

    lyr_for_text = await s.get(Lyrics, lt.track_id)
    if lyr_for_text is not None and lyr_for_text.text_id == lt.id:
        lyr_for_text.text_id = target.id
    if reads is not None:
        for rd in reads:
            if rd.text_id == lt.id:
                rd.text_id = target.id
    if variant_text is not None:
        for vid, (var_obj, cl_obj, cur_lt) in list(variant_text.items()):
            if cur_lt.id == lt.id:
                variant_text[vid] = (var_obj, cl_obj, target)

    await s.execute(update(Lyrics).where(Lyrics.text_id == lt.id).values(text_id=target.id))
    await s.execute(update(LyricsSourceRead).where(LyricsSourceRead.text_id == lt.id).values(text_id=target.id))
    await s.delete(lt)
    if lt in existing_texts:
        existing_texts.remove(lt)
    await s.flush()


async def _apply_variant_to_text_cluster(
    s: AsyncSession,
    track_id: int,
    v: LyricsVariant,
    cleaned: clean.CleanedLyrics,
    v_stripped: list[str],
    existing_texts: list[LyricText],
    existing_timings: list[LyricTiming],
    variant_text: dict[int, tuple[LyricsVariant, clean.CleanedLyrics, LyricText]],
    reads: list[LyricsSourceRead],
) -> LyricText:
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
            stripped_ads=v_stripped,
            sources=[v.source],
            is_manual=(v.source == archive.MANUAL_SOURCE),
            has_censor_masks=v_masked,
            created_at=now,
            updated_at=now,
        )
        s.add(matched_text)
        await s.flush()
        existing_texts.append(matched_text)
        return matched_text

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
    if v_stripped:
        merged_ads = list(matched_text.stripped_ads or [])
        for ad in v_stripped:
            if ad not in merged_ads:
                merged_ads.append(ad)
        matched_text.stripped_ads = merged_ads

    if not matched_text.is_manual and v_stripped and len(matched_text.lines_text) >= 3:
        stripped_set = {x.strip() for x in v_stripped if x.strip()}
        lt_lines = list(matched_text.lines_text)
        if lt_lines and lt_lines[0].strip() in stripped_set and len(lt_lines) >= 2:
            lt_lines = lt_lines[1:]
        if lt_lines and lt_lines[-1].strip() in stripped_set and len(lt_lines) >= 2:
            lt_lines = lt_lines[:-1]
        if lt_lines != matched_text.lines_text:
            new_hash = norm_hash_of(lt_lines)
            clash_lt = next((o for o in existing_texts if o.id != matched_text.id and o.norm_hash == new_hash), None)
            if clash_lt is not None:
                await _merge_lyric_texts(s, matched_text, clash_lt, existing_texts, existing_timings, variant_text, reads)
                return clash_lt
            matched_text.lines_text = lt_lines
            matched_text.norm_hash = new_hash
            matched_text.has_censor_masks = has_censor_masks(lt_lines)
    matched_text.updated_at = now
    return matched_text


async def sync_track_layers(
    s: AsyncSession,
    track_id: int,
    *,
    file_uid: str | None = None,
) -> tuple[list[LyricText], list[LyricTiming], list[str]]:
    """Project all stored `LyricsVariant` and `LyricsSourceRead` rows of `track_id` into clean `LyricText` clusters
    and scored `LyricTiming` layers."""
    track = await s.get(Track, track_id)
    t_title = track.title if track is not None else None
    t_artist = track.artist if track is not None else None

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

    # Drop legacy Whisper-only LyricText clusters and scrub any previously persisted section headers or edge credits
    for lt in list(existing_texts):
        if not lt.is_manual and list(lt.sources or []) == ["whisper"]:
            for tm in [x for x in existing_timings if x.text_id == lt.id]:
                await s.delete(tm)
                existing_timings.remove(tm)
            await s.delete(lt)
            existing_texts.remove(lt)
            continue
        scrubbed = clean.clean_lyrics_payload(
            None, "\n".join(lt.lines_text), track_title=t_title, track_artist=t_artist
        ).lines_text
        if scrubbed and scrubbed != lt.lines_text:
            new_hash = norm_hash_of(scrubbed)
            clash_lt = next((o for o in existing_texts if o.id != lt.id and o.norm_hash == new_hash), None)
            if clash_lt is None:
                lt.lines_text = scrubbed
                lt.norm_hash = new_hash
                lt.has_censor_masks = has_censor_masks(scrubbed)
            else:
                await _merge_lyric_texts(s, lt, clash_lt, existing_texts, existing_timings, None, reads)

    all_stripped: list[str] = []
    variant_text: dict[int, tuple[LyricsVariant, clean.CleanedLyrics, LyricText]] = {}
    variant_to_layer: dict[int, tuple[LyricText, LyricTiming | None]] = {}

    has_provider_text = any(
        v.source not in ("whisper", "instrumental", "aligned") and v.kind != "none" for v in variants
    )
    aligned_variants: list[tuple[LyricsVariant, clean.CleanedLyrics]] = []
    prepared_items: list[tuple[int, str, clean.CleanedLyrics, list[str]]] = []
    variant_by_id: dict[int, LyricsVariant] = {}

    for v in variants:
        if v.kind == "none" or v.source in ("instrumental", "whisper"):
            continue
        raw_lines = v.lines_json if isinstance(v.lines_json, list) else None
        cleaned = clean.clean_lyrics_payload(raw_lines, v.plain, track_title=t_title, track_artist=t_artist)
        if not cleaned.lines_text:
            continue
        prior_ads = (
            [x for x in raw_prior if isinstance(x, str) and x]
            if isinstance(v.details, dict) and isinstance((raw_prior := v.details.get("stripped_ads")), list)
            else []
        )
        v_stripped = list(dict.fromkeys([*prior_ads, *cleaned.stripped_ads]))
        if usable_whisper:
            cleaned, unsung_line = scrub_unsung_prevocal_edge(cleaned, whisper_words)
            if unsung_line and unsung_line not in v_stripped:
                v_stripped.append(unsung_line)
        if v.source == "aligned" and has_provider_text:
            for ad in v_stripped:
                if ad not in all_stripped:
                    all_stripped.append(ad)
            aligned_variants.append((v, cleaned))
            continue
        variant_by_id[v.id] = v
        prepared_items.append((v.id, v.source, cleaned, v_stripped))

    prepared_items = scrub_peer_consensus_edges(prepared_items)

    # Pass 1: cluster and upgrade canonical LyricText rows from real text sources (raw Whisper is never a visible text)
    for vid, _src, cleaned, v_stripped in prepared_items:
        for ad in v_stripped:
            if ad not in all_stripped:
                all_stripped.append(ad)
        v = variant_by_id[vid]
        matched_text = await _apply_variant_to_text_cluster(
            s, track_id, v, cleaned, v_stripped, existing_texts, existing_timings, variant_text, reads
        )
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

    track_clean_pool: list[str] = []
    for lt in existing_texts:
        for ln_txt in lt.lines_text:
            if not has_censor_masks([ln_txt]):
                track_clean_pool.append(ln_txt)

    # Uncensor canonical LyricText clusters themselves (e.g. from cross-cluster clean lines) BEFORE building timings or GPU MMS_FA
    if track_clean_pool:
        for lt in list(existing_texts):
            if not lt.has_censor_masks:
                continue
            unmasked_lines = uncensor_text_lines(lt.lines_text, track_clean_pool)
            if unmasked_lines != lt.lines_text:
                new_hash = norm_hash_of(unmasked_lines)
                clash_lt = next((o for o in existing_texts if o.id != lt.id and o.norm_hash == new_hash), None)
                if clash_lt is None:
                    lt.lines_text = unmasked_lines
                    lt.norm_hash = new_hash
                    lt.has_censor_masks = has_censor_masks(unmasked_lines)
                else:
                    await _merge_lyric_texts(s, lt, clash_lt, existing_texts, existing_timings, variant_text, reads)
        await s.flush()

    # Refresh any pre-existing LyricTiming rows whose parent LyricText got uncensored or had headers/edges stripped
    stripped_edge_set = {x.strip() for x in all_stripped if x.strip()}
    for tm in list(existing_timings):
        parent_lt = next((lt for lt in existing_texts if lt.id == tm.text_id), None)
        if parent_lt is None:
            continue
        cleaned_tm = clean.clean_lyrics_payload(
            tm.lines_json, None, track_title=t_title, track_artist=t_artist
        ).lines_json or tm.lines_json
        if stripped_edge_set and len(cleaned_tm) >= 3:
            if str(cleaned_tm[0].get("text") or "").strip() in stripped_edge_set:
                cleaned_tm = cleaned_tm[1:]
            if len(cleaned_tm) >= 2 and str(cleaned_tm[-1].get("text") or "").strip() in stripped_edge_set:
                cleaned_tm = cleaned_tm[:-1]
        pool_lines = list(parent_lt.lines_text) + track_clean_pool
        grafted_existing = clamp_runaway_word_ends(graft_clean_words_onto_timing(cleaned_tm, pool_lines))
        if grafted_existing != tm.lines_json:
            new_digest = hashlib.sha256(
                json.dumps(grafted_existing, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            clash = next(
                (o for o in existing_timings if o.id != tm.id and o.text_id == tm.text_id and o.source == tm.source and o.digest == new_digest),
                None,
            )
            if clash is not None:
                await s.execute(update(Lyrics).where(Lyrics.timing_id == tm.id).values(timing_id=clash.id))
                await s.execute(update(LyricsSourceRead).where(LyricsSourceRead.timing_id == tm.id).values(timing_id=clash.id))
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
            pool_lines = list(matched_text.lines_text) + track_clean_pool
            grafted = clamp_runaway_word_ends(graft_clean_words_onto_timing(cleaned.lines_json, pool_lines))
            t_source = "mms_fa" if v.source == "aligned" else v.source
            if t_source == "mms_fa" and is_unsplit_cjk_word_timing(grafted):
                variant_to_layer[v_id] = (matched_text, None)
                continue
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
        lt_timings = [x for x in existing_timings if x.text_id == lt.id]
        for tm in list(lt_timings):
            if tm.source == "mms_fa" and is_unsplit_cjk_word_timing(tm.lines_json):
                await s.delete(tm)
                existing_timings.remove(tm)
                lt_timings.remove(tm)
                continue
            metrics = evaluate_timing_against_whisper(tm.lines_json, whisper_words)
            tm.offset_ms = 0 if tm.source == "mms_fa" else metrics.offset_ms
            tm.drift_iqr_ms = metrics.drift_iqr_ms
            tm.anchored_lines = metrics.anchored_lines
            tm.score = round(_score_timing(tm), 4)

        for tm in lt_timings:
            if tm.source == "mms_fa":
                peer_div = _mms_peer_divergence_ms(
                    tm.lines_json,
                    lt_timings,
                    require_verified_peer=(tm.drift_iqr_ms is not None),
                )
                if peer_div is not None and peer_div > 2600:
                    tm.drift_iqr_ms = max(tm.drift_iqr_ms or 0, peer_div)
                tm.score = round(_score_timing(tm), 4)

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
    _whisper_words, whisper_lines, vocal_ratio = extract_whisper_words(analysis)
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
        if tm.drift_iqr_ms is None
        or tm.drift_iqr_ms <= (HEALTHY_WORD_MAX_IQR_MS if tm.kind == "word" else HEALTHY_SYNCED_MAX_IQR_MS)
    ]
    current_src = "mms_fa" if (lyr is not None and lyr.source == "aligned") else (lyr.source if lyr is not None else None)
    win_timing = (
        max(healthy_timings, key=lambda tm: (tm.score, tm.source == current_src))
        if healthy_timings
        else max(cand_timings, key=lambda tm: (tm.score, tm.source == current_src))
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
