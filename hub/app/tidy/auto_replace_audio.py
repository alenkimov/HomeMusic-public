"""Reconciliation of open audio/censor/uncensor proposals and Verify-Before-Swap replacement of broken files."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import activity, audit, listen, vocal_repair
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.jobs.scan_schedule import enqueue_scan
from app.library import acoustic, probe, quality, upgrade, verify, vocal_candidates
from app.library.files import main_of
from app.library.importer import TrackAlreadyFiled
from app.library.layout import library_abs
from app.lyrics import vocal_math
from app.matching.normalize import normalize_artist, normalize_title, same_version
from app.matching.score import artist_sim
from app.mixes import embedder
from app.models.accounts import User
from app.models.base import utcnow
from app.models.catalog import CatalogCache
from app.models.library import CandidateCheck, Track, TrackAudioAnalysis, TrackCatalogRef, TrackFile
from app.models.lyrics import Lyrics
from app.models.tidy import TidyProposal, TidyRun
from app.providers.base import Candidate, TrackQuery
from app.services import svc
from app.tidy import autopilot, kind_common, rules

log = logging.getLogger(__name__)

MAX_CANDIDATES_PER_TRACK = 5


def _file_ref(provider: str, provider_id: str) -> str:
    return f"file:{provider}:{provider_id}"


def _fmt_quality(codec: str | None, kbps: int | None) -> str:
    c = (codec or "audio").upper()
    return f"{c} {kbps} kbps" if kbps else c


def _parse_censor_hits(raw_hits: object) -> list[embedder.VocalCensorHit]:
    if not isinstance(raw_hits, list):
        return []
    out: list[embedder.VocalCensorHit] = []
    for item in raw_hits:
        if not isinstance(item, dict):
            continue
        at_raw = item.get("at_ms")
        if not isinstance(at_raw, (int, float)):
            continue
        end_raw = item.get("end_ms")
        conf_raw = item.get("confidence")
        out.append(embedder.VocalCensorHit(
            at_ms=int(at_raw),
            end_ms=int(end_raw) if isinstance(end_raw, (int, float)) else int(at_raw),
            word=str(item.get("word") or ""),
            kind=str(item.get("kind") or "mute"),
            confidence=float(conf_raw) if isinstance(conf_raw, (int, float)) else 0.9,
        ))
    return out


def _parse_transcript_words(transcript_json: object) -> tuple[list[str], list[embedder.VocalWord]]:
    if not isinstance(transcript_json, list):
        return [], []
    lines: list[str] = []
    words: list[embedder.VocalWord] = []
    for seg in transcript_json:
        if not isinstance(seg, dict):
            continue
        txt = str(seg.get("text") or "").strip()
        if txt:
            lines.append(txt)
        raw_words = seg.get("words")
        if isinstance(raw_words, list):
            for w in raw_words:
                if isinstance(w, dict) and w.get("text"):
                    t_s = w.get("t")
                    t_e = w.get("end")
                    if isinstance(t_s, (int, float)):
                        s_ms = int(t_s)
                        e_ms = int(t_e) if isinstance(t_e, (int, float)) else s_ms + 250
                        words.append(embedder.VocalWord(w=str(w["text"]).strip(), start_ms=s_ms, end_ms=e_ms))
        elif txt and isinstance(seg.get("t"), (int, float)):
            s_ms = int(seg["t"])
            for tok in txt.split():
                words.append(embedder.VocalWord(w=tok, start_ms=s_ms, end_ms=s_ms + 1500))
    return lines, words


async def _bound_catalog_duration(s: AsyncSession, track: Track) -> int | None:
    cat = track.catalog if isinstance(track.catalog, dict) else {}
    raw_dur = cat.get("duration_s")
    if isinstance(raw_dur, (int, float)) and raw_dur > 0:
        return round(float(raw_dur))
    refs = list(await s.scalars(select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id == track.id)))
    if track.ref and track.ref not in refs:
        refs.append(track.ref)
    cache_keys = [
        f"{src}:track:{ident}"
        for ref in refs
        if (src := ref.partition(":")[0]) and (ident := ref.partition(":")[2])
    ]
    if not cache_keys:
        return None
    for payload in await s.scalars(select(CatalogCache.payload_json).where(CatalogCache.key.in_(cache_keys))):
        val = (payload or {}).get("v") if isinstance(payload, dict) else None
        dur = val.get("duration_s") if isinstance(val, dict) else None
        if isinstance(dur, (int, float)) and dur > 0:
            return round(float(dur))
    return None


async def _save_candidate_check(
    s: AsyncSession,
    *,
    track_id: int,
    cand_ref: str,
    cand: Candidate,
    verdict: str,
    detail: str,
    duration_s: int | None = None,
    codec: str | None = None,
    bitrate_kbps: int | None = None,
    likeness: float | None = None,
) -> None:
    now = utcnow()
    stmt = insert(CandidateCheck).values(
        track_id=track_id,
        ref=cand_ref,
        provider=cand.provider[:40],
        title=(cand.title or "")[:300],
        artist=(cand.artist or "")[:300],
        duration_s=duration_s if duration_s is not None else cand.duration_s,
        codec=codec or None,
        bitrate_kbps=bitrate_kbps if bitrate_kbps is not None else cand.bitrate_kbps,
        verdict=verdict[:24],
        likeness=likeness,
        censor_count=0,
        detail=detail[:300],
        checked_at=now,
    ).on_conflict_do_update(
        index_elements=[CandidateCheck.track_id, CandidateCheck.ref],
        set_={
            "codec": codec or None,
            "bitrate_kbps": bitrate_kbps if bitrate_kbps is not None else cand.bitrate_kbps,
            "duration_s": duration_s if duration_s is not None else cand.duration_s,
            "verdict": verdict[:24],
            "likeness": likeness,
            "detail": detail[:300],
            "checked_at": now,
        },
    )
    await s.execute(stmt)
    await s.flush()


async def _yandex_track_id(s: AsyncSession, track: Track) -> str | None:
    if track.ref and track.ref.startswith("ym:"):
        return track.ref[3:] or None
    for ref in await s.scalars(select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id == track.id)):
        if ref.startswith("ym:") and ref[3:]:
            return ref[3:]
    return None


async def reconcile_open_audio_and_uncensor(s: AsyncSession) -> tuple[int, int]:
    """Deterministically prune false-alarm `censored_audio`, malformed `uncensor`, and full-length
    `truncated_audio` proposals, and mark vocal-proven `wrong_file` proposals `sure=True`.

    Returns `(dropped_count, promoted_sure_count)`.
    """
    dropped = 0
    promoted = 0

    # 1. Re-filter open `censored_audio` proposals with upgraded hit/duration/non-profanity/Whisper rules.
    cens_rows = (await s.execute(
        select(TidyProposal, Track, TrackFile, TrackAudioAnalysis)
        .join(Track, Track.id == TidyProposal.subject_id)
        .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .outerjoin(TrackAudioAnalysis, TrackAudioAnalysis.file_uid == TrackFile.uid)
        .where(TidyProposal.kind == "censored_audio", TidyProposal.state == "open")
    )).all()
    for prop, track, mf, ana in cens_rows:
        if mf is not None and ana is not None and (prop.was_json or {}).get("file_uid") == mf.uid:
            if ana.censor_hits_json is not None and not _parse_censor_hits(ana.censor_hits_json):
                await s.delete(prop)
                dropped += 1
                continue
        raw_hits = (ana.censor_hits_json if ana is not None and ana.censor_hits_json is not None else None)
        if raw_hits is None:
            raw_hits = (prop.show_json or {}).get("hits")
        parsed_hits = _parse_censor_hits(raw_hits)
        if not parsed_hits:
            continue
        _, w_words = _parse_transcript_words(ana.transcript_json if ana is not None else None)
        dur_ms = int(track.duration_s * 1000) if track.duration_s else None
        kept = vocal_repair.filter_censor_hits(parsed_hits, duration_ms=dur_ms, whisper_words=w_words)
        if not kept:
            if ana is not None:
                ana.censor_hits_json = []
            await s.delete(prop)
            dropped += 1

    # 2. Drop malformed `uncensor` proposals whose replacement tokens fail `rules.fits` (`{Orlando,}`, `b-`).
    unc_rows = (await s.execute(
        select(TidyProposal, Lyrics)
        .outerjoin(Lyrics, Lyrics.track_id == TidyProposal.subject_id)
        .where(TidyProposal.kind == "uncensor", TidyProposal.state == "open")
    )).all()
    for prop, lyr in unc_rows:
        replace_map = (prop.to_json or {}).get("replace")
        lines = kind_common.text_lines(lyr) if lyr is not None else []
        if not isinstance(replace_map, dict) or not replace_map or not lines:
            continue
        valid_words = True
        for k_str, words_val in replace_map.items():
            idx = int(k_str) if str(k_str).isdigit() else -1
            words_list = [str(w) for w in words_val] if isinstance(words_val, list) else []
            masks = rules.masks(lines[idx]) if 0 <= idx < len(lines) else []
            if len(words_list) != len(masks) or not masks or not all(
                rules.fits(m, w) is not None for m, w in zip(masks, words_list, strict=True)
            ):
                valid_words = False
                break
        if not valid_words:
            await s.delete(prop)
            dropped += 1

    # 3. Drop `truncated_audio` where bound catalog duration confirms full-length (`±8 s`).
    trunc_rows = (await s.execute(
        select(TidyProposal, Track)
        .join(Track, Track.id == TidyProposal.subject_id)
        .where(TidyProposal.kind == "truncated_audio", TidyProposal.state == "open")
    )).all()
    for prop, track in trunc_rows:
        cat_dur = await _bound_catalog_duration(s, track)
        if cat_dur and track.duration_s and abs(track.duration_s - cat_dur) <= vocal_repair.TRUNCATED_DURATION_TOL_S:
            await s.delete(prop)
            dropped += 1

    # 4. Mark `wrong_file` `sure=True` (verified false preview alarm) when isolated vocals sing >= 5 distinctive
    #    non-stopword lyrics AND catalog duration agrees within ±8 s.
    wf_rows = (await s.execute(
        select(TidyProposal, Track, Lyrics, TrackFile, TrackAudioAnalysis)
        .join(Track, Track.id == TidyProposal.subject_id)
        .outerjoin(Lyrics, Lyrics.track_id == Track.id)
        .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .outerjoin(TrackAudioAnalysis, TrackAudioAnalysis.file_uid == TrackFile.uid)
        .where(TidyProposal.kind == "wrong_file", TidyProposal.state == "open", TidyProposal.sure.is_(False))
    )).all()
    for prop, track, lyr, mf, ana in wf_rows:
        if lyr is None or lyr.kind == "none" or lyr.source == "whisper" or mf is None or ana is None:
            continue
        if (prop.was_json or {}).get("file_uid") != mf.uid:
            continue
        if ana.vocal_ratio is None or float(ana.vocal_ratio) < vocal_math.MIN_VOCAL_RATIO_WRONG:
            continue
        cat_dur = await _bound_catalog_duration(s, track)
        if not cat_dur or not track.duration_s or abs(track.duration_s - cat_dur) > 8:
            continue
        l_lines = kind_common.text_lines(lyr)
        w_lines, _ = _parse_transcript_words(ana.transcript_json)
        if not l_lines or not w_lines or not vocal_math.is_whisper_usable(w_lines):
            continue
        overlap, matched_words = vocal_math.distinctive_word_overlap(l_lines, w_lines, title=track.title)
        if (matched_words >= 5 and overlap >= 0.35) or (matched_words >= 8 and overlap >= 0.28):
            prop.sure = True
            prop.why = f"Вокал и длительность совпадают с песней ({matched_words} характерных слов, {round(overlap * 100)}%)"
            promoted += 1

    if dropped or promoted:
        await s.flush()
    return dropped, promoted


async def _search_replacement_candidates(
    track: Track,
    current_file: TrackFile,
    already_refs: set[str],
    *,
    expected_duration_s: int | None,
    yandex_id: str | None,
) -> list[Candidate]:
    query = TrackQuery(
        artist=track.artist,
        title=track.title,
        duration_s=expected_duration_s or track.duration_s,
        isrc=track.isrc,
        explicit=track.explicit,
        yandex_id=yandex_id,
    )
    found_all: list[Candidate] = []
    for name, provider in svc.providers.items():
        try:
            items = await provider.search(query, limit=5)
        except (*EXTERNAL_ERRORS, ValueError) as exc:
            log.debug("auto_replace: %s search failed for %s: %r", name, track.id, exc)
            continue
        found_all.extend(items)
    cur_url = (current_file.source_url or "").strip()
    want_art = normalize_artist(track.artist)
    want_title = normalize_title(track.title)
    seen = set(already_refs)
    out: list[Candidate] = []
    for cand in found_all:
        ref = _file_ref(cand.provider, cand.provider_id)
        if ref in seen:
            continue
        if cur_url and cand.page_url and cand.page_url.strip() == cur_url:
            continue
        if cand.artist and want_art.text and artist_sim(want_art, normalize_artist(cand.artist)) < 0.75:
            continue
        if cand.title and want_title.text:
            ct = normalize_title(cand.title)
            if (ct.text != want_title.text and (not ct.latin or ct.latin != want_title.latin)) or not same_version(want_title.version, ct.version):
                continue
        if expected_duration_s and cand.duration_s and abs(cand.duration_s - expected_duration_s) > 10:
            continue
        seen.add(ref)
        out.append(cand)
        if len(out) >= MAX_CANDIDATES_PER_TRACK:
            break
    return out


async def _verify_candidate_audio(
    kind: str,
    dl_path: Path,
    cur_abs: Path,
    info: probe.ProbeInfo,
    snap_track: Track,
    preview_ref: verify.PreviewRef | None,
    lyrics_target: vocal_candidates.LyricsTarget | None,
    l_lines: list[str],
    expected_duration_s: int | None,
) -> tuple[bool, float | None, str, str]:
    """Verify a downloaded replacement against preview and/or GPU vocal-lyrics analysis.

    Returns `(verified_ok, verified_sim, check_verdict, detail)`.
    """
    verified_sim: float | None = None
    verified_ok = False
    lyrics_probe: vocal_candidates.CandidateLyricsProbe | None = None
    has_censor_hits = False

    if preview_ref is not None:
        verified_sim = await verify.preview_likeness(dl_path, preview_ref)
        verified_ok = verified_sim is not None and verified_sim >= verify.PREVIEW_MATCH

    can_gpu = embedder.configured() and lyrics_target is not None
    if can_gpu and lyrics_target is not None:
        try:
            raw_bytes = await asyncio.to_thread(dl_path.read_bytes)
            async with embedder.EmbedderClient() as client:
                vres = await client.analyze_vocal_bytes(
                    raw_bytes,
                    suffix=dl_path.suffix or ".audio",
                    lyrics_lines=lyrics_target.lines,
                    expected_duration_ms=(expected_duration_s * 1000 if expected_duration_s else None),
                )
            lyrics_probe = vocal_candidates.evaluate_vocal_against_lyrics(lyrics_target, vres)
            chits = vocal_repair.filter_censor_hits(
                vres.censor_hits, duration_ms=round(info.duration_s * 1000), whisper_words=vres.words,
            )
            has_censor_hits = bool(chits)
        except (*EXTERNAL_ERRORS, embedder.EmbedderDown, OSError, TimeoutError, ValueError) as exc:
            log.debug("auto_replace: GPU vocal probe failed for %s: %r", snap_track.id, exc)

    if lyrics_probe is not None and lyrics_probe.lyrics_verdict in ("mismatch", "instrumental"):
        return (
            False,
            verified_sim,
            vocal_candidates.check_verdict_of(lyrics_probe),
            vocal_candidates.format_lyrics_detail(lyrics_probe),
        )

    if preview_ref is None and kind == "wrong_file" and lyrics_probe is not None:
        censored_block = bool(snap_track.explicit and has_censor_hits)
        verified_ok = (
            lyrics_probe.lyrics_verdict == "match"
            and lyrics_probe.distinctive_words >= vocal_candidates.LYRICS_MATCH_MIN_DIST_WORDS
            and not censored_block
        )
    elif preview_ref is None and kind == "truncated_audio" and l_lines and embedder.configured():
        if await asyncio.to_thread(cur_abs.is_file):
            fp_cur, fp_cand = await asyncio.gather(acoustic.of_file(cur_abs), acoustic.of_file(dl_path))
            alike = (
                round(await asyncio.to_thread(acoustic.likeness, fp_cur[0], fp_cand[0]), 3)
                if fp_cur and fp_cand
                else None
            )
            if alike is not None and alike >= acoustic.ALIKE and lyrics_probe is not None:
                verified_ok = (
                    lyrics_probe.lyrics_verdict == "match"
                    and lyrics_probe.distinctive_words >= 6
                    and not has_censor_hits
                )
                verified_sim = alike
            elif alike is not None and alike >= acoustic.ALIKE and lyrics_probe is None:
                try:
                    raw_bytes = await asyncio.to_thread(dl_path.read_bytes)
                    async with embedder.EmbedderClient() as client:
                        vres = await client.analyze_vocal_bytes(
                            raw_bytes, suffix=dl_path.suffix or ".audio", lyrics_lines=l_lines,
                        )
                    w_lines = [" ".join(w.w for w in vres.words)]
                    if float(vres.vocal_ratio) >= vocal_math.MIN_VOCAL_RATIO_WRONG and vocal_math.is_whisper_usable(w_lines):
                        ov, mw = vocal_math.distinctive_word_overlap(l_lines, w_lines, title=snap_track.title)
                        chits = vocal_repair.filter_censor_hits(
                            vres.censor_hits, duration_ms=round(info.duration_s * 1000), whisper_words=vres.words,
                        )
                        verified_ok = mw >= 6 and ov >= 0.45 and not chits
                        verified_sim = alike
                except (*EXTERNAL_ERRORS, embedder.EmbedderDown, OSError, TimeoutError, ValueError):
                    verified_ok = False

    if verified_ok:
        detail = (
            f"Подтверждено · {vocal_candidates.format_lyrics_detail(lyrics_probe)}"
            if lyrics_probe is not None
            else "Подтверждено"
        )
        return (True, verified_sim, "clean", detail)
    if lyrics_probe is not None:
        return (
            False,
            verified_sim,
            vocal_candidates.check_verdict_of(lyrics_probe),
            vocal_candidates.format_lyrics_detail(lyrics_probe),
        )
    return (False, verified_sim, "wrong_audio", "Не прошло сверку с превью/вокалом")


async def replace_confirmed_bad_files(
    *,
    limit: int = 20,
    run_id: int | None = None,
    respect_listening: bool = False,
) -> int:
    """Verify-Before-Swap background replacement for open `wrong_file` and genuinely truncated `truncated_audio`."""
    async with session_scope() as s:
        trust = await autopilot.trust(s)
        allowed_kinds = tuple(k for k in ("wrong_file", "truncated_audio") if trust.of(k) == "auto")
        if not allowed_kinds:
            return 0
        actor_id = (await s.execute(select(User.id).where(User.is_admin).order_by(User.id).limit(1))).scalar_one_or_none()
        if actor_id is None:
            return 0
        prop_ids = list(await s.scalars(
            select(TidyProposal.id)
            .where(
                TidyProposal.kind.in_(allowed_kinds),
                TidyProposal.state == "open",
                TidyProposal.sure.is_(False),
            )
            .order_by(TidyProposal.id)
            .limit(limit)
        ))
    if not prop_ids:
        return 0

    replaced_total = 0
    staging_root = get_settings().staging_dir
    await asyncio.to_thread(staging_root.mkdir, parents=True, exist_ok=True)

    for prop_id in prop_ids:
        if activity.listening():
            if respect_listening:
                break
            await asyncio.sleep(1.5)
        async with session_scope() as s:
            prop = await s.get(TidyProposal, prop_id)
            if prop is None or prop.state != "open":
                continue
            track = await s.get(Track, prop.subject_id)
            cur_file = await main_of(s, prop.subject_id)
            if track is None or cur_file is None or (prop.was_json or {}).get("file_uid") != cur_file.uid:
                continue
            cat_dur = await _bound_catalog_duration(s, track)
            ym_id = await _yandex_track_id(s, track)
            already_refs = set(await s.scalars(select(CandidateCheck.ref).where(CandidateCheck.track_id == track.id)))
            lyr = await s.get(Lyrics, track.id)
            l_lines = kind_common.text_lines(lyr) if (lyr is not None and lyr.kind != "none" and lyr.source != "whisper") else []
            lyrics_target = await vocal_candidates.load_track_lyrics_target(s, track.id)
            cat = track.catalog if isinstance(track.catalog, dict) else {}
            prev_url = cat.get("preview_url") if isinstance(cat.get("preview_url"), str) else None
            snap_track = Track(
                id=track.id, artist=track.artist, title=track.title,
                duration_s=track.duration_s, ref=track.ref, isrc=track.isrc, explicit=track.explicit,
            )
            snap_file = TrackFile(
                id=cur_file.id, uid=cur_file.uid, track_id=cur_file.track_id, path=cur_file.path,
                codec=cur_file.codec, bitrate_kbps=cur_file.bitrate_kbps,
                source=cur_file.source, source_url=cur_file.source_url,
                preview_likeness=cur_file.preview_likeness, main=True,
            )
            kind = prop.kind

        preview_ref = await verify.fetch_preview_ref(ref=snap_track.ref, preview_url=prev_url, isrc=snap_track.isrc) if acoustic.available() else None
        can_lyrics_wrong_file = kind == "wrong_file" and lyrics_target is not None and embedder.configured()
        can_lyrics_truncated = kind == "truncated_audio" and bool(l_lines) and embedder.configured() and acoustic.available()
        if preview_ref is None and not can_lyrics_wrong_file and not can_lyrics_truncated:
            continue

        candidates = await _search_replacement_candidates(
            snap_track, snap_file, already_refs, expected_duration_s=cat_dur, yandex_id=ym_id,
        )
        if not candidates:
            continue

        cur_abs = library_abs(snap_file.path)
        for cand in candidates:
            provider = svc.providers.get(cand.provider)
            if provider is None:
                continue
            cand_ref = _file_ref(cand.provider, cand.provider_id)
            with TemporaryDirectory(prefix="autofix-", dir=staging_root) as tmp_dir:
                try:
                    dl_path = await provider.fetch(cand, Path(tmp_dir))
                    info = await probe.probe(dl_path)
                    if not info.duration_s:
                        raise probe.ProbeError("empty audio")
                except (*EXTERNAL_ERRORS, probe.ProbeError, OSError, TimeoutError, ValueError) as exc:
                    async with session_scope() as s:
                        await _save_candidate_check(
                            s, track_id=snap_track.id, cand_ref=cand_ref, cand=cand,
                            verdict="error", detail=f"Ошибка скачивания ({type(exc).__name__})",
                        )
                    continue

                dur_bad = False
                if kind == "truncated_audio":
                    min_dur = (cat_dur - 5) if cat_dur else ((snap_track.duration_s or 0) + 25)
                    dur_bad = info.duration_s < min_dur
                elif cat_dur and abs(info.duration_s - cat_dur) > 8:
                    dur_bad = True
                if dur_bad:
                    async with session_scope() as s:
                        await _save_candidate_check(
                            s, track_id=snap_track.id, cand_ref=cand_ref, cand=cand,
                            verdict="wrong_audio", duration_s=round(info.duration_s),
                            codec=info.codec, bitrate_kbps=info.bitrate_kbps,
                            detail=f"Неподходящая длительность ({round(info.duration_s)} с)",
                        )
                    continue

                new_rank = quality.rank(info.codec, info.bitrate_kbps)
                if new_rank is not None and new_rank < 160:
                    async with session_scope() as s:
                        await _save_candidate_check(
                            s, track_id=snap_track.id, cand_ref=cand_ref, cand=cand,
                            verdict="wrong_audio", duration_s=round(info.duration_s),
                            codec=info.codec, bitrate_kbps=info.bitrate_kbps,
                            detail=f"Низкий битрейт ({_fmt_quality(info.codec, info.bitrate_kbps)})",
                        )
                    continue

                verified_ok, verified_sim, check_verdict, check_detail = await _verify_candidate_audio(
                    kind, dl_path, cur_abs, info, snap_track, preview_ref, lyrics_target, l_lines, cat_dur,
                )
                if not verified_ok:
                    async with session_scope() as s:
                        await _save_candidate_check(
                            s, track_id=snap_track.id, cand_ref=cand_ref, cand=cand,
                            verdict=check_verdict, duration_s=round(info.duration_s),
                            codec=info.codec, bitrate_kbps=info.bitrate_kbps,
                            likeness=verified_sim, detail=check_detail,
                        )
                    continue

                fmt = _fmt_quality(info.codec, info.bitrate_kbps)
                label_ru = (
                    "полный файл"
                    if kind == "truncated_audio"
                    else "верный файл по превью"
                    if preview_ref is not None
                    else "верный файл по вокалу"
                )
                reason = f"Автозамена на {label_ru} ({cand.provider}, {fmt})"
                swapped = False
                try:
                    async with session_scope() as s:
                        live_track = await s.get(Track, snap_track.id)
                        live_file = await main_of(s, snap_track.id)
                        live_prop = await s.get(TidyProposal, prop_id)
                        if (
                            live_track is None
                            or live_file is None
                            or live_file.uid != snap_file.uid
                            or live_prop is None
                            or live_prop.state != "open"
                        ):
                            break
                        prev_likeness = live_file.preview_likeness
                        eff_run_id = run_id
                        if eff_run_id is None:
                            run_row = TidyRun(found=1, done=1, finished_at=utcnow())
                            s.add(run_row)
                            await s.flush()
                            eff_run_id = run_row.id
                        # Mark accepted BEFORE `take_picked` so `files._check_recording` does not drop this proposal row.
                        live_prop.state = "accepted"
                        live_prop.auto = True
                        live_prop.sure = True
                        live_prop.run_id = eff_run_id
                        live_prop.decided_at = utcnow()
                        live_prop.decided_by = None
                        live_prop.why = reason
                        await s.flush()
                        with audit.as_actor(
                            "rule",
                            label="Правило · Наведение порядка",
                            reason=reason,
                            ref_type="tidy_proposal",
                            ref_id=prop_id,
                        ):
                            upg = await upgrade.take_picked(
                                s,
                                actor_id,
                                live_track,
                                dl_path,
                                codec=info.codec,
                                bitrate_kbps=info.bitrate_kbps,
                                provider=cand.provider,
                                source_url=cand.page_url,
                                duration_s=info.duration_s,
                                likeness=verified_sim,
                                expected_file_uid=snap_file.uid,
                                note=f"автозамена ({cand.provider}, {fmt})",
                            )
                        new_file = await main_of(s, live_track.id)
                        if new_file is not None and preview_ref is not None and verified_sim is not None:
                            new_file.preview_likeness = verified_sim
                            new_file.preview_checked_at = utcnow()
                        await _save_candidate_check(
                            s, track_id=snap_track.id, cand_ref=cand_ref, cand=cand,
                            verdict="clean", duration_s=round(info.duration_s),
                            codec=info.codec, bitrate_kbps=info.bitrate_kbps,
                            likeness=verified_sim, detail=f"{check_detail} · {fmt}",
                        )
                        live_prop.undo_json = {
                            "replaced": True,
                            "file_uid": snap_file.uid,
                            "prev_likeness": prev_likeness,
                            "new_file_uid": new_file.uid if new_file is not None else None,
                            "upgrade_id": upg.id if upg is not None else None,
                            "was_event_id": upg.was_event_id if upg is not None else None,
                        }
                        live_prop.show_json = {
                            **(live_prop.show_json or {}),
                            "replaced_with": f"{cand.provider} · {fmt}",
                            "replaced_ref": cand_ref,
                        }
                        await enqueue_scan(s)
                        swapped = True
                except TrackAlreadyFiled:
                    swapped = False
                if swapped:
                    await listen.forget(f"lib:{snap_track.id}")
                    if snap_track.ref:
                        await listen.forget(snap_track.ref)
                    bus.broadcast("tidy", {"kind": "answered"})
                    replaced_total += 1
                    break
    return replaced_total
