"""GPU vocal-vs-lyrics verification for candidate files and consensus-lyrics wrong-file detection.

Used by:
- file picker (`app.api.file_picker`) — cluster-deduplicated GPU listening & persistent `CandidateCheck` badges;
- vocal worker (`app.vocal`) — flag `wrong_file` instead of deleting consensus lyrics when audio sings another song;
- tidy audits (`app.tidy.vocal_match`, `app.tidy.scan_wrong_audio`, `app.tidy.auto_replace_audio`).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import EXTERNAL_ERRORS
from app.library import verify
from app.lyrics import vocal_math
from app.lyrics.judge import EXTERNAL_SOURCES
from app.mixes import embedder
from app.models.base import utcnow
from app.models.library import CandidateCheck, Track
from app.models.lyrics import Lyrics, LyricsVariant, LyricText
from app.providers.base import Candidate, file_ref

log = logging.getLogger(__name__)

LyricsVerdict = Literal["match", "partial", "mismatch", "instrumental"]

VOCAL_INSTRUMENTAL_CANDIDATE_MAX = 0.07
LYRICS_MATCH_MIN_SIM = 0.38
LYRICS_MATCH_DIST_MIN_SIM = 0.25
LYRICS_MATCH_MIN_DIST_WORDS = 5
CORROBORATE_MIN_SIM = 0.72
MIN_TARGET_LINES = 3
MAX_PROBE_CLUSTERS = 3
_SHA_CACHE_MAX = 256
_CURRENT_ALIKE_DEPRIORITIZE = 0.87

_NON_EXT_SOURCES = frozenset({"whisper", "aligned", "manual", "none", "instrumental", "hub", "library"})
_INSTRUMENTAL_TITLE_RE = re.compile(
    r"\b(?:instrumental|karaoke|минус|минусовка|караоке|инструментал(?:ьная)?)\b",
    re.I,
)
_DETAIL_PCT_RE = re.compile(r"(?:·|\()\s*(\d{1,3})\s*%")
_DETAIL_VOCAL_RE = re.compile(r"вокал\s+(\d{1,3})\s*%", re.I)

_VERDICT_TO_CHECK: dict[LyricsVerdict, str] = {
    "match": "lyrics_match",
    "partial": "lyrics_partial",
    "mismatch": "wrong_lyrics",
    "instrumental": "instrumental",
}
_CHECK_TO_VERDICT: dict[str, LyricsVerdict] = {
    "lyrics_match": "match",
    "lyrics_partial": "partial",
    "wrong_lyrics": "mismatch",
    "instrumental": "instrumental",
}
_PROTECTED_CHECK_VERDICTS = frozenset({"clean", "censored"})

_sha_cache: OrderedDict[tuple[str, str], CandidateLyricsProbe] = OrderedDict()


@dataclass(frozen=True)
class LyricsTarget:
    track_id: int
    lines: list[str]
    ext_source_count: int
    is_consensus: bool
    is_manual: bool
    is_instrumental_title: bool
    title: str
    norm_hash: str


@dataclass(frozen=True)
class CandidateLyricsProbe:
    lyrics_verdict: LyricsVerdict
    lyrics_match: float
    vocal_ratio: float
    distinctive_words: int


@dataclass(frozen=True)
class CandidateMeta:
    provider: str
    title: str
    artist: str
    duration_s: int | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None


@dataclass(frozen=True)
class ConsensusMismatch:
    ext_count: int
    is_manual: bool
    sim: float
    dist_words: int
    vocal_ratio: float


@dataclass(frozen=True)
class CheckVocalBadge:
    lyrics_verdict: LyricsVerdict | None = None
    lyrics_match: float | None = None
    vocal_ratio: float | None = None


def _clean_lines(raw: list[str]) -> list[str]:
    return [ln.strip() for ln in raw if ln and ln.strip()]


def _lines_of_lyrics(lyr: Lyrics) -> list[str]:
    if lyr.lines_json:
        return _clean_lines([str(item.get("text") or "") for item in lyr.lines_json if isinstance(item, dict)])
    if lyr.plain:
        return _clean_lines(lyr.plain.splitlines())
    return []


def _lines_of_variant(var: LyricsVariant) -> list[str]:
    if var.lines_json:
        return _clean_lines([str(item.get("text") or "") for item in var.lines_json if isinstance(item, dict)])
    if var.plain:
        return _clean_lines(var.plain.splitlines())
    return []


def _is_external_source(src: str | None) -> bool:
    return bool(src and (src in EXTERNAL_SOURCES or src not in _NON_EXT_SOURCES))


def _words_to_texts(words: list[embedder.VocalWord]) -> list[str]:
    """Group Whisper word tokens into line-sized chunks so loop/hallucination filters work as intended."""
    if not words:
        return []
    out: list[str] = []
    cur: list[str] = []
    prev_end: int | None = None
    for item in words:
        tok = item.w.strip()
        if not tok:
            continue
        if cur and (len(cur) >= 12 or (prev_end is not None and item.start_ms - prev_end >= 1000)):
            out.append(" ".join(cur))
            cur = []
        cur.append(tok)
        prev_end = item.end_ms
    if cur:
        out.append(" ".join(cur))
    return out


def format_lyrics_detail(probe: CandidateLyricsProbe) -> str:
    match_pct = round(probe.lyrics_match * 100)
    vocal_pct = round(probe.vocal_ratio * 100)
    if probe.lyrics_verdict == "match":
        return f"Поёт этот текст · {match_pct}% · вокал {vocal_pct}%"
    if probe.lyrics_verdict == "partial":
        return f"Похожий текст · {match_pct}% · вокал {vocal_pct}%"
    if probe.lyrics_verdict == "mismatch":
        return f"Не тот текст · {match_pct}% · вокал {vocal_pct}%"
    return f"Без вокала (минус) · вокал {vocal_pct}%"


def check_verdict_of(probe: CandidateLyricsProbe) -> str:
    return _VERDICT_TO_CHECK[probe.lyrics_verdict]


def _detail_verdict(detail: str) -> LyricsVerdict | None:
    if "Поёт этот текст" in detail:
        return "match"
    if "Похожий текст" in detail:
        return "partial"
    if "Не тот текст" in detail:
        return "mismatch"
    if "Без вокала (минус)" in detail:
        return "instrumental"
    return None


def parse_check_vocal(check: CandidateCheck) -> CheckVocalBadge:
    """Recover structured vocal-lyrics badge fields from a stored `CandidateCheck` row."""
    detail = check.detail or ""
    verdict = _CHECK_TO_VERDICT.get(check.verdict) or _detail_verdict(detail)
    if verdict is None:
        return CheckVocalBadge()
    vocal_ratio: float | None = None
    if (vm := _DETAIL_VOCAL_RE.search(detail)) is not None:
        vocal_ratio = round(min(100, int(vm.group(1))) / 100.0, 3)
    lyrics_match: float | None = None
    if verdict != "instrumental" and (pm := _DETAIL_PCT_RE.search(detail)) is not None:
        lyrics_match = round(min(100, int(pm.group(1))) / 100.0, 3)
    return CheckVocalBadge(lyrics_verdict=verdict, lyrics_match=lyrics_match, vocal_ratio=vocal_ratio)


def evaluate_vocal_against_lyrics(target: LyricsTarget, res: embedder.VocalAnalysis) -> CandidateLyricsProbe:
    """Compare GPU Whisper output for a candidate file against `target.lines`."""
    vr = float(res.vocal_ratio)
    whisper_lines = _words_to_texts(res.words)
    cleaned = vocal_math.strip_whisper_hallucinations(whisper_lines)
    sim, cross_script = vocal_math.vocal_lyrics_similarity(target.lines, whisper_lines, cleaned_w=cleaned)
    _dist_ov, dist_words = vocal_math.distinctive_word_overlap(
        target.lines, whisper_lines, title=target.title, cleaned_w=cleaned,
    )
    bucket, _ = vocal_math.classify_match(target.lines, whisper_lines, vocal_ratio=vr, cleaned_w=cleaned)
    auto_tr = vocal_math.is_whisper_auto_translation(target.lines, cleaned)
    if vr < VOCAL_INSTRUMENTAL_CANDIDATE_MAX and not target.is_instrumental_title:
        verdict: LyricsVerdict = "instrumental"
    elif (
        bucket == "same"
        or sim >= LYRICS_MATCH_MIN_SIM
        or (sim >= LYRICS_MATCH_DIST_MIN_SIM and dist_words >= LYRICS_MATCH_MIN_DIST_WORDS)
    ):
        verdict = "match"
    elif bucket == "wrong" and dist_words <= 1 and not cross_script and not auto_tr:
        verdict = "mismatch"
    else:
        verdict = "partial"
    return CandidateLyricsProbe(
        lyrics_verdict=verdict,
        lyrics_match=round(sim, 3),
        vocal_ratio=round(vr, 3),
        distinctive_words=dist_words,
    )


def evaluate_consensus_mismatch(
    target: LyricsTarget,
    whisper_lines: list[str],
    *,
    vocal_ratio: float | None,
) -> ConsensusMismatch | None:
    """Return mismatch evidence when consensus/manual lyrics clearly disagree with usable same-script vocals."""
    if not target.is_consensus or vocal_ratio is None or vocal_ratio < vocal_math.MIN_VOCAL_RATIO_WRONG:
        return None
    cleaned = vocal_math.strip_whisper_hallucinations(whisper_lines)
    if not vocal_math.is_whisper_usable(whisper_lines, cleaned=cleaned):
        return None
    if vocal_math.is_whisper_auto_translation(target.lines, cleaned):
        return None
    sim, cross_script = vocal_math.vocal_lyrics_similarity(target.lines, whisper_lines, cleaned_w=cleaned)
    if cross_script:
        return None
    bucket, _ = vocal_math.classify_match(target.lines, whisper_lines, vocal_ratio=vocal_ratio, cleaned_w=cleaned)
    if bucket != "wrong":
        return None
    _ov, dist_words = vocal_math.distinctive_word_overlap(
        target.lines, whisper_lines, title=target.title, cleaned_w=cleaned,
    )
    if dist_words > 1:
        return None
    return ConsensusMismatch(
        ext_count=target.ext_source_count,
        is_manual=target.is_manual,
        sim=round(sim, 3),
        dist_words=dist_words,
        vocal_ratio=round(float(vocal_ratio), 3),
    )


def format_consensus_wrong_file_why(mismatch: ConsensusMismatch, *, preview_sim: float | None = None) -> str:
    pct = round(mismatch.sim * 100)
    prev_note = f" (превью {round(preview_sim * 100)}%)" if preview_sim is not None else ""
    if mismatch.ext_count >= 2:
        return f"Текст подтверждён {mismatch.ext_count} источниками, но в аудиофайле поётся другой текст ({pct}%){prev_note}"
    return f"Текст закреплён вручную, но в аудиофайле поётся другой текст ({pct}%){prev_note}"


async def corroborated_external_sources(
    s: AsyncSession,
    track_id: int,
    lines: list[str],
    *,
    primary_source: str | None = None,
    text_id: int | None = None,
) -> tuple[int, bool]:
    """Count distinct external lyric providers corroborating `lines` across `LyricText` and `LyricsVariant`."""
    sources: set[str] = set()
    is_manual_lt = False
    if _is_external_source(primary_source) and primary_source is not None:
        sources.add(primary_source)

    lt_rows = list(await s.scalars(select(LyricText).where(LyricText.track_id == track_id)))
    for lt in lt_rows:
        matched = (text_id is not None and lt.id == text_id)
        if not matched and lt.lines_text:
            sim, _ = vocal_math.vocal_lyrics_similarity(lines, lt.lines_text, cleaned_w=lt.lines_text)
            matched = sim >= CORROBORATE_MIN_SIM
        if not matched:
            continue
        if lt.is_manual:
            is_manual_lt = True
        for src in lt.sources or []:
            if _is_external_source(src):
                sources.add(src)

    variants = list(await s.scalars(select(LyricsVariant).where(LyricsVariant.track_id == track_id)))
    for var in variants:
        if not _is_external_source(var.source) or var.source in sources:
            continue
        v_lines = _lines_of_variant(var)
        if not v_lines:
            continue
        sim, _ = vocal_math.vocal_lyrics_similarity(lines, v_lines, cleaned_w=v_lines)
        if sim >= CORROBORATE_MIN_SIM:
            sources.add(var.source)

    return len(sources), is_manual_lt


async def load_track_lyrics_target(s: AsyncSession, track_id: int) -> LyricsTarget | None:
    """Load reliable track lyrics and corroboration metadata for GPU candidate checks and wrong-file audits."""
    lyr = await s.get(Lyrics, track_id)
    if lyr is None or lyr.kind == "none" or lyr.source == "whisper":
        return None
    lines = _lines_of_lyrics(lyr)
    if not lines and lyr.text_id is not None:
        lt = await s.get(LyricText, lyr.text_id)
        if lt is not None and lt.lines_text:
            lines = _clean_lines(lt.lines_text)
    if len(lines) < MIN_TARGET_LINES:
        return None
    ext_count, is_manual_lt = await corroborated_external_sources(
        s, track_id, lines, primary_source=lyr.source, text_id=lyr.text_id,
    )
    track = await s.get(Track, track_id)
    title = track.title if track is not None else ""
    version = track.version if track is not None else ""
    is_manual = bool(lyr.text_pinned or lyr.source == "manual" or is_manual_lt)
    is_instrumental_title = bool(_INSTRUMENTAL_TITLE_RE.search(f"{title} {version or ''}"))
    norm_hash = hashlib.sha1("\n".join(lines).encode("utf-8")).hexdigest()[:16]
    return LyricsTarget(
        track_id=track_id,
        lines=lines,
        ext_source_count=ext_count,
        is_consensus=(ext_count >= 2 or is_manual),
        is_manual=is_manual,
        is_instrumental_title=is_instrumental_title,
        title=title,
        norm_hash=norm_hash,
    )


async def load_cached_checks(
    s: AsyncSession,
    track_id: int,
    refs: list[str],
) -> dict[str, CandidateLyricsProbe]:
    """Load already-persisted vocal-lyrics probes for `(track_id, refs)` so re-analysis skips GPU calls."""
    if not refs:
        return {}
    rows = list(await s.scalars(
        select(CandidateCheck).where(CandidateCheck.track_id == track_id, CandidateCheck.ref.in_(refs))
    ))
    out: dict[str, CandidateLyricsProbe] = {}
    for row in rows:
        badge = parse_check_vocal(row)
        if badge.lyrics_verdict is None or badge.vocal_ratio is None:
            continue
        if badge.lyrics_verdict != "instrumental" and badge.lyrics_match is None:
            continue
        out[row.ref] = CandidateLyricsProbe(
            lyrics_verdict=badge.lyrics_verdict,
            lyrics_match=badge.lyrics_match or 0.0,
            vocal_ratio=badge.vocal_ratio,
            distinctive_words=0,
        )
    return out


async def persist_candidate_probes(
    s: AsyncSession,
    track_id: int,
    verified: list[verify.VerifiedCandidate],
    probes: dict[str, CandidateLyricsProbe],
    meta_by_key: dict[str, CandidateMeta],
) -> None:
    """Upsert vocal-lyrics verdicts into `CandidateCheck`, preserving existing `clean`/`censored` censor checks."""
    keys = [v.key for v in verified if v.key in probes and v.key in meta_by_key]
    if not keys:
        return
    existing = {
        row.ref: row.verdict
        for row in await s.scalars(
            select(CandidateCheck).where(CandidateCheck.track_id == track_id, CandidateCheck.ref.in_(keys))
        )
    }
    now = utcnow()
    for v in verified:
        probe = probes.get(v.key)
        meta = meta_by_key.get(v.key)
        if probe is None or meta is None:
            continue
        if existing.get(v.key) in _PROTECTED_CHECK_VERDICTS:
            continue
        verdict = check_verdict_of(probe)
        detail = format_lyrics_detail(probe)[:300]
        stmt = insert(CandidateCheck).values(
            track_id=track_id,
            ref=v.key,
            provider=meta.provider[:40],
            title=(meta.title or "")[:300],
            artist=(meta.artist or "")[:300],
            duration_s=meta.duration_s,
            codec=meta.codec,
            bitrate_kbps=meta.bitrate_kbps,
            verdict=verdict[:24],
            likeness=v.like_current,
            censor_count=0,
            detail=detail,
            checked_at=now,
        ).on_conflict_do_update(
            index_elements=[CandidateCheck.track_id, CandidateCheck.ref],
            set_={
                "codec": meta.codec,
                "bitrate_kbps": meta.bitrate_kbps,
                "duration_s": meta.duration_s,
                "verdict": verdict[:24],
                "likeness": v.like_current,
                "detail": detail,
                "checked_at": now,
            },
        )
        await s.execute(stmt)
    await s.flush()


def fmt_quality(codec: str | None, bitrate_kbps: int | None, *, fallback: str = "audio") -> str:
    """Human-readable codec + bitrate label for replacement audit notes and check rows."""
    c = (codec or "").upper()
    parts = [c, f"{bitrate_kbps} kbps" if bitrate_kbps else ""]
    return " ".join(p for p in parts if p) or fallback


async def save_candidate_check(
    s: AsyncSession,
    *,
    track_id: int,
    cand: Candidate,
    verdict: str,
    detail: str,
    cand_ref: str | None = None,
    duration_s: int | None = None,
    codec: str | None = None,
    bitrate_kbps: int | None = None,
    likeness: float | None = None,
    censor_count: int = 0,
) -> None:
    """Upsert a lightweight candidate evaluation result into `candidate_checks`."""
    ref = cand_ref or file_ref(cand.provider, cand.provider_id)
    now = utcnow()
    eff_duration = duration_s if duration_s is not None else cand.duration_s
    eff_bitrate = bitrate_kbps if bitrate_kbps is not None else cand.bitrate_kbps
    stmt = insert(CandidateCheck).values(
        track_id=track_id,
        ref=ref,
        provider=cand.provider[:40],
        title=(cand.title or "")[:300],
        artist=(cand.artist or "")[:300],
        duration_s=eff_duration,
        codec=codec or None,
        bitrate_kbps=eff_bitrate,
        verdict=verdict[:24],
        likeness=likeness,
        censor_count=censor_count,
        detail=detail[:300],
        checked_at=now,
    ).on_conflict_do_update(
        index_elements=[CandidateCheck.track_id, CandidateCheck.ref],
        set_={
            "codec": codec or None,
            "bitrate_kbps": eff_bitrate,
            "duration_s": eff_duration,
            "verdict": verdict[:24],
            "likeness": likeness,
            "censor_count": censor_count,
            "detail": detail[:300],
            "checked_at": now,
        },
    )
    await s.execute(stmt)
    await s.flush()


def _sha_cache_get(sha: str, norm_hash: str) -> CandidateLyricsProbe | None:
    key = (sha, norm_hash)
    hit = _sha_cache.get(key)
    if hit is not None:
        _sha_cache.move_to_end(key)
    return hit


def _sha_cache_put(sha: str, norm_hash: str, probe: CandidateLyricsProbe) -> None:
    key = (sha, norm_hash)
    _sha_cache[key] = probe
    _sha_cache.move_to_end(key)
    while len(_sha_cache) > _SHA_CACHE_MAX:
        _sha_cache.popitem(last=False)


def _cluster_rep(members: list[verify.VerifiedCandidate], paths_by_key: dict[str, Path]) -> verify.VerifiedCandidate | None:
    ordered = sorted(members, key=lambda m: (m.recommended, m.preview_sim or -1.0), reverse=True)
    for m in ordered:
        if m.key in paths_by_key:
            return m
    return None


def _cluster_priority(members: list[verify.VerifiedCandidate]) -> tuple[object, ...]:
    failed_preview = all(m.matches_preview is False for m in members)
    like_cur = any(m.like_current is not None and m.like_current >= _CURRENT_ALIKE_DEPRIORITIZE for m in members)
    any_rec = any(m.recommended for m in members)
    return (failed_preview, like_cur, not any_rec)


async def probe_clusters_against_lyrics(
    verified: list[verify.VerifiedCandidate],
    paths_by_key: dict[str, Path],
    target: LyricsTarget | None,
    *,
    expected_duration_s: int | None = None,
    cached_by_key: dict[str, CandidateLyricsProbe] | None = None,
    max_clusters: int = MAX_PROBE_CLUSTERS,
    client: embedder.EmbedderClient | None = None,
) -> dict[str, CandidateLyricsProbe]:
    """Listen to at most 1 representative per acoustic cluster via GPU Whisper and propagate verdicts to peers."""
    if not verified or target is None:
        return {}
    clusters: dict[str, list[verify.VerifiedCandidate]] = {}
    for v in verified:
        clusters.setdefault(v.cluster, []).append(v)

    probes: dict[str, CandidateLyricsProbe] = {}
    pending_clusters: list[list[verify.VerifiedCandidate]] = []
    cached = cached_by_key or {}
    for members in clusters.values():
        hit = next((cached[m.key] for m in members if m.key in cached), None)
        if hit is not None:
            for m in members:
                probes[m.key] = hit
        else:
            pending_clusters.append(members)

    if not pending_clusters or (client is None and not embedder.configured()):
        return probes

    pending_clusters.sort(key=_cluster_priority)
    if len(pending_clusters) > max_clusters:
        pending_clusters = [c for c in pending_clusters if not all(m.matches_preview is False for m in c)]

    expected_ms = expected_duration_s * 1000 if expected_duration_s and expected_duration_s > 0 else None
    gpu_calls = 0

    async def run_with(active_client: embedder.EmbedderClient) -> None:
        nonlocal gpu_calls
        for members in pending_clusters:
            rep = _cluster_rep(members, paths_by_key)
            if rep is None:
                continue
            path = paths_by_key[rep.key]
            try:
                raw_bytes = await asyncio.to_thread(path.read_bytes)
            except OSError as exc:
                log.debug("vocal_candidates: read failed for %s: %r", rep.key, exc)
                continue
            sha = hashlib.sha256(raw_bytes).hexdigest()
            result = _sha_cache_get(sha, target.norm_hash)
            if result is None:
                if gpu_calls >= max_clusters:
                    continue
                gpu_calls += 1
                try:
                    vres = await active_client.analyze_vocal_bytes(
                        raw_bytes,
                        suffix=path.suffix or ".audio",
                        lyrics_lines=target.lines,
                        expected_duration_ms=expected_ms,
                    )
                except (*EXTERNAL_ERRORS, embedder.EmbedderDown, OSError, TimeoutError, ValueError) as exc:
                    log.debug("vocal_candidates: GPU probe failed for %s: %r", rep.key, exc)
                    continue
                result = evaluate_vocal_against_lyrics(target, vres)
                _sha_cache_put(sha, target.norm_hash, result)
            for m in members:
                probes[m.key] = result

    if client is not None:
        await run_with(client)
    else:
        async with embedder.EmbedderClient() as own_client:
            await run_with(own_client)
    return probes


def _note_for_probe(probe: CandidateLyricsProbe) -> str:
    pct = round(probe.lyrics_match * 100)
    if probe.lyrics_verdict == "match":
        return f"поёт этот текст ({pct}%)"
    if probe.lyrics_verdict == "partial":
        return f"похожий текст ({pct}%)"
    if probe.lyrics_verdict == "mismatch":
        return f"не тот текст ({pct}%)"
    return "без вокала (минус)"


def apply_lyrics_probes(
    verified: list[verify.VerifiedCandidate],
    samples: list[verify.CandidateSample],
    probes: dict[str, CandidateLyricsProbe],
    *,
    has_preview: bool,
    guard_uncensored: bool = False,
) -> list[verify.VerifiedCandidate]:
    """Disqualify mismatched/instrumental candidates, re-select `recommended`, and enrich notes with lyrics verdicts."""
    if not verified or not probes:
        return verified
    sample_by_key = {s.key: s for s in samples}
    eligible: list[verify.VerifiedCandidate] = []
    for v in verified:
        probe = probes.get(v.key)
        if probe is not None and probe.lyrics_verdict in ("mismatch", "instrumental"):
            continue
        if has_preview and (v.preview_sim is None or v.preview_sim < verify.PREVIEW_MAYBE):
            continue
        eligible.append(v)

    def rank_key(v: verify.VerifiedCandidate) -> tuple[object, ...]:
        probe = probes.get(v.key)
        s = sample_by_key[v.key]
        is_match = probe is not None and probe.lyrics_verdict == "match"
        is_partial = probe is not None and probe.lyrics_verdict == "partial"
        prev_ok = bool(v.matches_preview)
        prev_maybe = v.preview_sim is not None and v.preview_sim >= verify.PREVIEW_MAYBE
        return (
            is_match,
            prev_ok,
            prev_maybe,
            is_partial,
            round(probe.lyrics_match, 3) if probe is not None else -1.0,
            v.censored_gaps == 0,
            -v.censored_gaps,
            bool(s.trusted_uncensored) if guard_uncensored else True,
            s.blown_from_kbps is None,
            v.cluster_size,
            round(v.preview_sim, 2) if v.preview_sim is not None else 0.0,
            verify.codec_rank(s.codec),
            s.bitrate_kbps or 0,
            round(s.meta_score, 3),
        )

    winner_key = max(eligible, key=rank_key).key if eligible else None
    out: list[verify.VerifiedCandidate] = []
    for v in verified:
        probe = probes.get(v.key)
        note = v.note
        if probe is not None:
            extra = _note_for_probe(probe)
            note = f"{note}; {extra}" if note else extra
        out.append(replace(v, recommended=(v.key == winner_key), note=note))
    return out
