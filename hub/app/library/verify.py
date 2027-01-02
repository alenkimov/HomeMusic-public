"""Acoustic recording verification: catalog 30s preview matching, multi-source consensus clustering, and censor-gap
comparison across candidate audio files.

Used by:
- downloads / imports (`app.jobs.downloads`) — verify a candidate against the catalog preview and escalate to 2-3
  providers for consensus + uncensored selection when needed;
- file picker (`app.api.file_picker`) — cluster candidates and highlight the Hub's recommended recording;
- grey-track background autofill (`app.grey_tracks`) — accept auto-fetched files only when verified;
- tidy library audit (`app.tidy.scan_wrong_audio`) — flag already-downloaded files that do not match the catalog preview.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app.errors import EXTERNAL_ERRORS
from app.identity.recordings import SAME_AUDIO
from app.library import acoustic
from app.matching.normalize import fingerprint
from app.net import make_client
from app.services import svc

log = logging.getLogger(__name__)

# Bit-agreement thresholds between a full recording and a 30s catalog preview (`acoustic.contains`).
PREVIEW_MATCH = 0.80  # confident match to the catalog recording
PREVIEW_MAYBE = 0.72  # borderline (heavy remaster / live / noisy encode)
PREVIEW_WRONG = 0.68  # clearly a different recording (typical unrelated song is 0.45..0.62)

MAX_PREVIEW_BYTES = 4 * 1024 * 1024
PREVIEW_TIMEOUT_S = 12.0

_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None


def _http() -> httpx.AsyncClient:
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client.is_closed or _client_loop is not loop:
        _client = make_client(timeout=PREVIEW_TIMEOUT_S)
        _client_loop = loop
    return _client


async def aclose() -> None:
    global _client, _client_loop
    client, _client, _client_loop = _client, None, None
    if client is not None and not client.is_closed:
        await client.aclose()


@dataclass(frozen=True)
class PreviewRef:
    chroma: list[int]
    duration_s: float
    source: str
    url: str


@dataclass(frozen=True)
class CandidateSample:
    key: str
    path: Path
    bitrate_kbps: int | None = None
    codec: str | None = None
    duration_s: float | None = None
    meta_score: float = 0.0
    trusted_uncensored: bool = False
    blown_from_kbps: int | None = None


@dataclass(frozen=True)
class VerifiedCandidate:
    key: str
    cluster: str
    cluster_size: int
    recommended: bool
    matches_preview: bool | None
    preview_sim: float | None
    like_current: float | None
    verdict_current: str | None
    censored_gaps: int
    note: str


def codec_rank(codec: str | None) -> int:
    c = (codec or "").lower()
    if c in ("flac", "alac", "wav"):
        return 3
    if c in ("opus", "aac", "m4a", "ogg", "vorbis"):
        return 2
    return 1


async def resolve_preview_url(
    *,
    ref: str | None = None,
    deezer_track_id: str | None = None,
    preview_url: str | None = None,
    isrc: str | None = None,
    artist: str | None = None,
    title: str | None = None,
) -> tuple[str, str] | None:
    """Find a fresh official 30s preview `(source, url)` Apple-first, then silent Deezer ISRC fallback."""
    if preview_url and preview_url.startswith(("http://", "https://")) and "dzcdn.net" not in preview_url:
        src = "apple" if "apple.com" in preview_url else "catalog"
        return (src, preview_url)

    if ref and ref.startswith("am:") and svc.apple is not None:
        try:
            t = await svc.apple.get_track(ref[3:])
            if t and t.preview_url:
                return ("apple", t.preview_url)
        except EXTERNAL_ERRORS as e:
            log.debug("verify: apple preview(%s) failed: %r", ref, e)

    if svc.apple is not None and artist and title:
        try:
            target_fp = fingerprint(artist, title)
            for t in await svc.apple.search_tracks(artist, title, limit=5):
                if t.preview_url and fingerprint(t.artist, t.title) == target_fp:
                    return ("apple", t.preview_url)
        except EXTERNAL_ERRORS as e:
            log.debug("verify: apple search preview(%s - %s) failed: %r", artist, title, e)

    if isrc and svc.deezer is not None:
        try:
            t = await svc.deezer.get_track_by_isrc(isrc)
            if t and t.preview_url:
                return ("deezer", t.preview_url)
        except EXTERNAL_ERRORS as e:
            log.debug("verify: deezer isrc(%s) failed: %r", isrc, e)

    dz_id = deezer_track_id or (ref[3:] if ref and ref.startswith("dz:") else None)
    if dz_id and svc.deezer is not None:
        try:
            url = await svc.deezer.preview_url(dz_id)
            if url:
                return ("deezer", url)
        except EXTERNAL_ERRORS as e:
            log.debug("verify: deezer preview_url(%s) failed: %r", dz_id, e)

    if preview_url and preview_url.startswith(("http://", "https://")):
        return ("deezer", preview_url)

    return None


async def fetch_preview_ref(
    *,
    ref: str | None = None,
    deezer_track_id: str | None = None,
    preview_url: str | None = None,
    isrc: str | None = None,
    artist: str | None = None,
    title: str | None = None,
) -> PreviewRef | None:
    """Download the catalog's 30s preview into a temp file and extract its Chromaprint."""
    if not acoustic.available():
        return None
    resolved = await resolve_preview_url(
        ref=ref, deezer_track_id=deezer_track_id, preview_url=preview_url,
        isrc=isrc, artist=artist, title=title,
    )
    if resolved is None:
        return None
    source, url = resolved
    try:
        r = await _http().get(url)
        r.raise_for_status()
        data = r.content
    except (httpx.HTTPError, OSError, TimeoutError) as e:
        log.debug("verify: preview download failed (%s): %r", source, e)
        return None
    if not data or len(data) > MAX_PREVIEW_BYTES:
        return None
    suffix = ".m4a" if ".m4a" in url.lower() else ".mp3"
    with TemporaryDirectory(prefix="hm-preview-") as tmp:
        p = Path(tmp) / f"preview{suffix}"
        await asyncio.to_thread(p.write_bytes, data)
        fp = await acoustic.of_whole(p)
    if fp is None or len(fp[0]) < 40:
        return None
    return PreviewRef(chroma=fp[0], duration_s=fp[1], source=source, url=url)


async def preview_likeness_with_chroma(path: Path, preview: PreviewRef) -> tuple[float | None, bytes | None]:
    """How closely `path` contains the catalog's 30s `preview` (0..1), plus packed Chromaprint bytes for reuse."""
    fp = await acoustic.of_whole(path)
    if fp is None:
        return None, None
    sim = round(await asyncio.to_thread(acoustic.contains, fp[0], preview.chroma), 3)
    return sim, acoustic.pack(fp[0])


async def preview_likeness(path: Path, preview: PreviewRef) -> float | None:
    """How closely `path` contains the catalog's 30s `preview` (0..1)."""
    sim, _ = await preview_likeness_with_chroma(path, preview)
    return sim


def _verdict(score: float | None) -> str | None:
    if score is None:
        return None
    return "same" if score >= SAME_AUDIO else "alike" if score >= acoustic.ALIKE else "other"


def _quality_key(sample: CandidateSample, preview_sim: float | None, censored_gaps: int, guard: bool) -> tuple[object, ...]:
    """Higher tuple = better candidate inside the winning cluster."""
    return (
        censored_gaps == 0,
        -censored_gaps,
        bool(sample.trusted_uncensored) if guard else True,
        sample.blown_from_kbps is None,
        round(preview_sim, 2) if preview_sim is not None else 0.0,
        codec_rank(sample.codec),
        sample.bitrate_kbps or 0,
        round(sample.meta_score, 3),
    )


def _label_of(index: int) -> str:
    return chr(ord("A") + index) if index < 26 else f"G{index + 1}"


async def analyze_candidates(
    samples: list[CandidateSample],
    *,
    preview: PreviewRef | None = None,
    current_path: Path | None = None,
    guard_uncensored: bool = False,
) -> list[VerifiedCandidate]:
    """Fingerprint, cluster, compare against preview/current file, detect quiet censor gaps within each cluster,
    and pick the Hub's recommended candidate."""
    if not samples:
        return []

    paths = [s.path for s in samples]
    fps_list = await asyncio.gather(*(acoustic.of_whole(p) for p in paths))
    has_current = current_path is not None and await asyncio.to_thread(current_path.is_file)
    current_fp = await acoustic.of_whole(current_path) if has_current and current_path is not None else None

    fps: dict[str, tuple[list[int], float] | None] = {s.key: fp for s, fp in zip(samples, fps_list, strict=True)}

    def compute_scores() -> tuple[
        dict[str, float | None],
        dict[str, float | None],
        dict[tuple[int, int], float],
    ]:
        p_sims: dict[str, float | None] = {}
        c_sims: dict[str, float | None] = {}
        pair_sims: dict[tuple[int, int], float] = {}
        for i, s in enumerate(samples):
            fp = fps[s.key]
            p_sims[s.key] = round(acoustic.contains(fp[0], preview.chroma), 3) if fp and preview else None
            c_sims[s.key] = round(acoustic.likeness(fp[0], current_fp[0]), 3) if fp and current_fp else None
            if fp is None:
                continue
            for j in range(i + 1, len(samples)):
                fp_j = fps[samples[j].key]
                if fp_j is not None:
                    pair_sims[(i, j)] = round(acoustic.likeness(fp[0], fp_j[0]), 3)
        return p_sims, c_sims, pair_sims

    p_sims, c_sims, pair_sims = await asyncio.to_thread(compute_scores)

    # Union-Find clustering for recordings that sound alike (>= acoustic.ALIKE).
    parent = list(range(len(samples)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for (i, j), sim in pair_sims.items():
        if sim >= acoustic.ALIKE:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri

    groups_by_root: dict[int, list[int]] = {}
    for i in range(len(samples)):
        groups_by_root.setdefault(find(i), []).append(i)

    # Rank clusters: preview-confirmed first, then consensus size, then best preview/meta score.
    def cluster_rank(members: list[int]) -> tuple[object, ...]:
        best_prev = max((p_sims[samples[i].key] or 0.0) for i in members)
        preview_ok = best_prev >= PREVIEW_MATCH if preview is not None else False
        preview_maybe = best_prev >= PREVIEW_MAYBE if preview is not None else False
        best_meta = max(samples[i].meta_score for i in members)
        return (preview_ok, preview_maybe, len(members), round(best_prev, 2), round(best_meta, 3))

    ordered_groups = sorted(groups_by_root.values(), key=cluster_rank, reverse=True)
    cluster_name: dict[int, str] = {}
    cluster_size: dict[int, int] = {}
    for g_idx, members in enumerate(ordered_groups):
        lbl = _label_of(g_idx)
        for i in members:
            cluster_name[i] = lbl
            cluster_size[i] = len(members)

    # Detect muted censor cuts inside each multi-member cluster by comparing against cluster peers.
    censored_counts: dict[int, int] = {i: 0 for i in range(len(samples))}
    for members in ordered_groups:
        if len(members) < 2:
            continue
        # Compare up to the first 4 members in the cluster pairwise to keep latency bounded.
        subset = members[:4]
        for a_pos in range(len(subset)):
            for b_pos in range(a_pos + 1, len(subset)):
                ia, ib = subset[a_pos], subset[b_pos]
                lo, hi = (ia, ib) if ia < ib else (ib, ia)
                if pair_sims.get((lo, hi), 0.0) < acoustic.PARTS_MIN_ALIKE:
                    continue
                gaps = await acoustic.differences(samples[ia].path, samples[ib].path)
                mine_quiet = sum(1 for g in gaps if g.quieter == "mine")
                other_quiet = sum(1 for g in gaps if g.quieter == "other")
                if mine_quiet > other_quiet:
                    censored_counts[ia] = max(censored_counts[ia], mine_quiet)
                elif other_quiet > mine_quiet:
                    censored_counts[ib] = max(censored_counts[ib], other_quiet)

    # Pick recommended candidate from the top cluster (unless preview exists and even the top cluster failed it).
    recommended_idx: int | None = None
    if ordered_groups:
        top_members = ordered_groups[0]
        top_prev = max((p_sims[samples[i].key] or 0.0) for i in top_members)
        if preview is None or top_prev >= PREVIEW_MAYBE:
            recommended_idx = max(
                top_members,
                key=lambda i: _quality_key(samples[i], p_sims[samples[i].key], censored_counts[i], guard_uncensored),
            )

    out: list[VerifiedCandidate] = []
    for i, sample in enumerate(samples):
        psim = p_sims[sample.key]
        csim = c_sims[sample.key]
        matches_prev = (psim >= PREVIEW_MATCH) if psim is not None else None
        cgaps = censored_counts[i]
        notes: list[str] = []
        if psim is not None:
            pct = round(psim * 100)
            if psim >= PREVIEW_MATCH:
                notes.append(f"совпадает с каталогом ({pct}%)")
            elif psim >= PREVIEW_MAYBE:
                notes.append(f"похожа на каталог ({pct}%)")
            else:
                notes.append(f"не совпадает с каталогом ({pct}%)")
        if cluster_size[i] >= 2:
            notes.append(f"группа {cluster_name[i]} · {cluster_size[i]} похожих")
        if cgaps > 0:
            notes.append(f"вырезано фрагментов: {cgaps}")
        elif cluster_size[i] >= 2 and any(
            censored_counts[m] > 0 for m in range(len(samples)) if cluster_name[m] == cluster_name[i]
        ):
            notes.append("без вырезок")
        out.append(VerifiedCandidate(
            key=sample.key,
            cluster=cluster_name[i],
            cluster_size=cluster_size[i],
            recommended=i == recommended_idx,
            matches_preview=matches_prev,
            preview_sim=psim,
            like_current=csim,
            verdict_current=_verdict(csim),
            censored_gaps=cgaps,
            note="; ".join(notes),
        ))
    return out
