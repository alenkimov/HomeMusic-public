"""Automatic uncensored-version search, candidate GPU verification, and safe auto-replacement for `censored_audio`.

For tracks where GPU vocal analysis detected censorship (`TidyProposal(kind="censored_audio", state="open")`):
1. Searches uncensored reupload sources (`yt_reupload`, `soundcloud`) and alternative audio providers.
2. Skips candidates already evaluated in `candidate_checks` for that track (zero redundant downloads).
3. Downloads each candidate into a short-lived `TemporaryDirectory` (deleted immediately after inspection — never kept
   on disk or sent to `.trash`).
4. Evaluates acoustic likeness (`Chromaprint`) + GPU vocal stem/lyrics/censor check (`embedder /vocal/analyze-bytes`)
   and saves a lightweight `CandidateCheck` row (`clean` | `censored` | `wrong_audio` | `wrong_lyrics` | `error`) so
   the file picker (`FindFile`) immediately displays AI badges for every checked candidate.
5. When a verified `clean` candidate matches the studio recording (`likeness >= SAME_AUDIO`) and «Замена треков с
   цензурой» trust is `"auto"`, replaces the main file via `upgrade.take_picked` (moving the old censored file to
   `.trash` for 30 days, preserving Navidrome IDs/likes/playlists, and recording the replacement in the journal).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, listen, vocal
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.identity.recordings import SAME_AUDIO
from app.jobs.scan_schedule import enqueue_scan
from app.library import acoustic, probe, upgrade
from app.library.files import main_of
from app.library.importer import TrackAlreadyFiled
from app.library.layout import library_abs
from app.mixes import embedder
from app.models.accounts import User
from app.models.base import utcnow
from app.models.library import CandidateCheck, Track, TrackFile
from app.models.tidy import TidyProposal
from app.providers.base import Candidate, TrackQuery, file_ref
from app.providers.reuploads import order_reuploads
from app.services import svc
from app.tidy import autopilot, vocal_match

log = logging.getLogger(__name__)

MAX_CANDIDATES_PER_TRACK = 6
MAX_TRACKS_PER_BATCH = 2
MIN_AUTO_BITRATE_RATIO = 0.65  # don't auto-replace 320 kbps with a 96 kbps potato rip


def _clock(ms: int) -> str:
    sec = max(0, ms // 1000)
    return f"{sec // 60}:{sec % 60:02d}"


def _fmt_quality(codec: str | None, bitrate_kbps: int | None) -> str:
    parts = [(codec or "").upper(), f"{bitrate_kbps} kbps" if bitrate_kbps else ""]
    return " ".join(p for p in parts if p) or "аудио"


async def checks_for_track(s: AsyncSession, track_id: int) -> list[CandidateCheck]:
    """Return all cached AI candidate checks for `track_id` (most recent first)."""
    return list((await s.execute(
        select(CandidateCheck)
        .where(CandidateCheck.track_id == track_id)
        .order_by(CandidateCheck.checked_at.desc())
    )).scalars())


async def _likeness(mine: Path, other: Path) -> float | None:
    a, b = await asyncio.gather(acoustic.of_file(mine), acoustic.of_file(other))
    return round(await asyncio.to_thread(acoustic.likeness, a[0], b[0]), 3) if a and b else None


async def _save_check(
    s: AsyncSession,
    *,
    track_id: int,
    cand: Candidate,
    verdict: str,
    detail: str,
    codec: str | None = None,
    bitrate_kbps: int | None = None,
    duration_s: int | None = None,
    likeness: float | None = None,
    censor_count: int = 0,
) -> None:
    ref = file_ref(cand.provider, cand.provider_id)
    now = utcnow()
    stmt = insert(CandidateCheck).values(
        track_id=track_id,
        ref=ref,
        provider=cand.provider[:40],
        title=(cand.title or "")[:300],
        artist=(cand.artist or "")[:300],
        duration_s=duration_s if duration_s is not None else cand.duration_s,
        codec=(codec or None),
        bitrate_kbps=bitrate_kbps if bitrate_kbps is not None else cand.bitrate_kbps,
        verdict=verdict[:24],
        likeness=likeness,
        censor_count=censor_count,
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
            "censor_count": censor_count,
            "detail": detail[:300],
            "checked_at": now,
        },
    )
    await s.execute(stmt)
    await s.flush()


async def _search_candidates(
    track: Track,
    current_file: TrackFile,
    already_refs: set[str],
) -> list[Candidate]:
    """Search reupload and alternative providers for uncensored candidates, deduplicated and duration-filtered."""
    query = TrackQuery(
        artist=track.artist,
        title=track.title,
        duration_s=track.duration_s,
        explicit=True,
    )
    reup_names = {p.name for p in svc.reupload_providers()}
    ordered_providers = [
        *svc.reupload_providers(),
        *(p for name, p in svc.providers.items() if name not in reup_names),
    ]
    raw_reups: list[Candidate] = []
    raw_others: list[Candidate] = []
    for provider in ordered_providers:
        try:
            found = await provider.search(query, limit=6)
        except (*EXTERNAL_ERRORS, ValueError) as exc:
            log.debug("uncensor: %s search failed for %s: %r", provider.name, track.id, exc)
            continue
        if provider.name in reup_names:
            raw_reups.extend(found)
        else:
            raw_others.extend(found)

    ordered = [*order_reuploads(raw_reups), *raw_others]
    seen: set[str] = set(already_refs)
    cur_url = (current_file.source_url or "").strip()
    out: list[Candidate] = []
    for cand in ordered:
        ref = file_ref(cand.provider, cand.provider_id)
        if ref in seen:
            continue
        if cur_url and cand.page_url and cand.page_url.strip() == cur_url:
            continue
        if track.duration_s and cand.duration_s:
            tol = max(12, round(track.duration_s * 0.08))
            if abs(cand.duration_s - track.duration_s) > tol:
                continue
        seen.add(ref)
        out.append(cand)
        if len(out) >= MAX_CANDIDATES_PER_TRACK:
            break
    return out


def _bitrate_acceptable(old_file: TrackFile, new_codec: str | None, new_kbps: int | None) -> bool:
    if (new_codec or "").lower() in ("flac", "alac", "wav", "aiff"):
        return True
    old_kbps = old_file.bitrate_kbps or 0
    if old_kbps <= 0 or not new_kbps:
        return True
    return new_kbps >= max(128, round(old_kbps * MIN_AUTO_BITRATE_RATIO))


async def check_track_proposal(
    proposal_id: int,
    *,
    client: embedder.EmbedderClient,
) -> tuple[int, bool]:
    """Search and evaluate uncensored candidates for one open `censored_audio` proposal.

    Returns `(candidates_checked, replaced_automatically)`.
    """
    async with session_scope() as s:
        prop = await s.get(TidyProposal, proposal_id)
        if prop is None or prop.state != "open" or prop.kind != "censored_audio":
            return 0, False
        track = await s.get(Track, prop.subject_id)
        current_file = await main_of(s, prop.subject_id)
        if track is None or current_file is None:
            return 0, False
        if (prop.was_json or {}).get("file_uid") != current_file.uid:
            return 0, False
        trust_level = (await autopilot.trust(s)).of("censored_audio")
        if trust_level == "off":
            return 0, False
        actor_id = (await s.execute(select(User.id).where(User.is_admin).order_by(User.id).limit(1))).scalar_one_or_none()
        req = await vocal.prepare_vocal_request(s, track, current_file)
        already_refs = set((await s.execute(
            select(CandidateCheck.ref).where(CandidateCheck.track_id == track.id)
        )).scalars())
        current_path = library_abs(current_file.path)
        snapshot_track = Track(
            id=track.id, artist=track.artist, title=track.title, duration_s=track.duration_s,
            ref=track.ref, explicit=track.explicit,
        )
        snapshot_file = TrackFile(
            id=current_file.id, uid=current_file.uid, track_id=current_file.track_id, path=current_file.path,
            codec=current_file.codec, bitrate_kbps=current_file.bitrate_kbps,
            source=current_file.source, source_url=current_file.source_url, main=True,
        )

    if not current_path.is_file():
        return 0, False

    candidates = await _search_candidates(snapshot_track, snapshot_file, already_refs)
    if not candidates:
        return 0, False

    staging_root = get_settings().staging_dir
    staging_root.mkdir(parents=True, exist_ok=True)
    checked = 0
    replaced = False
    clean_found: tuple[Candidate, probe.ProbeInfo, float | None] | None = None

    for cand in candidates:
        provider = svc.providers.get(cand.provider)
        if provider is None:
            continue
        with TemporaryDirectory(prefix="uncens-", dir=staging_root) as tmp_dir:
            try:
                dl_path = await provider.fetch(cand, Path(tmp_dir))
                info = await probe.probe(dl_path)
                if not info.duration_s:
                    raise probe.ProbeError("empty audio")
            except (*EXTERNAL_ERRORS, probe.ProbeError, OSError, TimeoutError, ValueError) as exc:
                async with session_scope() as s:
                    await _save_check(
                        s, track_id=snapshot_track.id, cand=cand, verdict="error",
                        detail=f"Не удалось скачать/прочитать ({type(exc).__name__})",
                    )
                checked += 1
                continue

            alike = await _likeness(current_path, dl_path)
            if alike is not None and alike < acoustic.ALIKE:
                async with session_scope() as s:
                    await _save_check(
                        s, track_id=snapshot_track.id, cand=cand, verdict="wrong_audio",
                        codec=info.codec, bitrate_kbps=info.bitrate_kbps, duration_s=round(info.duration_s),
                        likeness=alike, detail=f"Другой звук (сходство {round(alike * 100)}%)",
                    )
                checked += 1
                continue

            raw_bytes = await asyncio.to_thread(dl_path.read_bytes)
            res = await client.analyze_vocal_bytes(
                raw_bytes,
                suffix=dl_path.suffix or ".audio",
                lyrics_lines=req.lines,
                line_starts_ms=req.line_starts,
                language=req.lang_hint,
                watch_words=req.watch,
            )
            checked += 1
            whisper_texts = [str(x.get("text") or "") for x in vocal.words_to_lines(res.words)]
            bucket, sim = vocal_match.classify_match(req.lines, whisper_texts)
            if float(res.vocal_ratio) < vocal.VOCAL_INSTRUMENTAL_MAX or bucket == "wrong":
                async with session_scope() as s:
                    await _save_check(
                        s, track_id=snapshot_track.id, cand=cand, verdict="wrong_lyrics",
                        codec=info.codec, bitrate_kbps=info.bitrate_kbps, duration_s=round(info.duration_s),
                        likeness=alike,
                        detail=f"Другой текст или инструментал (сходство {round(sim * 100)}%)",
                    )
                continue

            if res.censor_hits:
                places = ", ".join(
                    f"{_clock(h.at_ms)} («{h.word}», {'бип' if h.kind == 'bleep' else 'тишина'})"
                    for h in res.censor_hits[:3]
                )
                async with session_scope() as s:
                    await _save_check(
                        s, track_id=snapshot_track.id, cand=cand, verdict="censored",
                        codec=info.codec, bitrate_kbps=info.bitrate_kbps, duration_s=round(info.duration_s),
                        likeness=alike, censor_count=len(res.censor_hits),
                        detail=f"Обнаружена цензура: {places}",
                    )
                continue

            # Clean candidate found!
            fmt = _fmt_quality(info.codec, info.bitrate_kbps)
            sim_note = f"звук {round(alike * 100)}%" if alike is not None else "текст подтверждён"
            clean_detail = f"Без цензуры · {sim_note} · {fmt}"
            async with session_scope() as s:
                await _save_check(
                    s, track_id=snapshot_track.id, cand=cand, verdict="clean",
                    codec=info.codec, bitrate_kbps=info.bitrate_kbps, duration_s=round(info.duration_s),
                    likeness=alike, censor_count=0, detail=clean_detail,
                )
            clean_found = (cand, info, alike)

            can_auto = (
                trust_level == "auto"
                and actor_id is not None
                and alike is not None
                and alike >= SAME_AUDIO
                and _bitrate_acceptable(snapshot_file, info.codec, info.bitrate_kbps)
            )
            if can_auto and actor_id is not None:
                try:
                    async with session_scope() as s:
                        live_track = await s.get(Track, snapshot_track.id)
                        live_file = await main_of(s, snapshot_track.id)
                        live_prop = await s.get(TidyProposal, proposal_id)
                        if (
                            live_track is None
                            or live_file is None
                            or live_file.uid != snapshot_file.uid
                            or live_prop is None
                            or live_prop.state != "open"
                        ):
                            break
                        reason = f"Автозамена на версию без цензуры ({cand.provider}, {fmt})"
                        with audit.as_actor(
                            "ai",
                            label="BS-RoFormer + Whisper",
                            reason=reason,
                            ref_type="tidy_proposal",
                            ref_id=proposal_id,
                        ):
                            await upgrade.take_picked(
                                s,
                                actor_id,
                                live_track,
                                dl_path,
                                codec=info.codec,
                                bitrate_kbps=info.bitrate_kbps,
                                provider=cand.provider,
                                source_url=cand.page_url,
                                duration_s=info.duration_s,
                                likeness=alike,
                                expected_file_uid=snapshot_file.uid,
                                note=f"автозамена версии без цензуры ({cand.provider}, {fmt})",
                            )
                        new_file = await main_of(s, live_track.id)
                        if new_file is not None:
                            new_req = await vocal.prepare_vocal_request(s, live_track, new_file)
                            await vocal.apply_vocal_result(s, live_track, new_file, new_req, res)
                        live_prop.state = "accepted"
                        live_prop.auto = True
                        live_prop.by = "ai"
                        live_prop.decided_at = utcnow()
                        live_prop.decided_by = None
                        live_prop.why = f"Автозамена на версию без цензуры ({cand.provider}, {fmt})"
                        live_prop.show_json = {
                            **(live_prop.show_json or {}),
                            "replaced_with": f"{cand.provider} · {fmt}",
                            "replaced_ref": file_ref(cand.provider, cand.provider_id),
                        }
                        await enqueue_scan(s)
                    await listen.forget(f"lib:{snapshot_track.id}")
                    if snapshot_track.ref:
                        await listen.forget(snapshot_track.ref)
                    bus.broadcast("tidy", {"kind": "answered"})
                    replaced = True
                    log.info(
                        "uncensor: auto-replaced track %s (%s — %s) with clean %s (%s)",
                        snapshot_track.id, snapshot_track.artist, snapshot_track.title, cand.provider, fmt,
                    )
                except TrackAlreadyFiled:
                    log.info("uncensor: track %s changed concurrently during auto-replace", snapshot_track.id)
            break

    # Update the open proposal with summary when not auto-replaced.
    if not replaced and checked > 0:
        async with session_scope() as s:
            live_prop = await s.get(TidyProposal, proposal_id)
            if live_prop is not None and live_prop.state == "open":
                total_checked = int(await s.scalar(
                    select(func.count(CandidateCheck.id)).where(CandidateCheck.track_id == snapshot_track.id)
                ) or 0)
                show = dict(live_prop.show_json or {})
                show["checked_count"] = total_checked
                if clean_found is not None:
                    c_cand, c_info, _ = clean_found
                    fmt = _fmt_quality(c_info.codec, c_info.bitrate_kbps)
                    show["clean_candidate"] = {
                        "ref": file_ref(c_cand.provider, c_cand.provider_id),
                        "provider": c_cand.provider,
                        "quality": fmt,
                    }
                    base_why = live_prop.why.split(" · проверено")[0].split(" · найдена")[0]
                    live_prop.why = f"{base_why} · найдена чистая версия ({c_cand.provider}, {fmt})"[:295]
                else:
                    base_why = live_prop.why.split(" · проверено")[0]
                    live_prop.why = f"{base_why} · проверено вариантов: {total_checked}, чистой пока нет"[:295]
                live_prop.show_json = show
        bus.broadcast("tidy", {"kind": "checked"})

    return checked, replaced


async def process_batch(limit: int = MAX_TRACKS_PER_BATCH) -> int:
    """Process up to `limit` open `censored_audio` proposals looking for uncensored versions."""
    if not embedder.configured():
        return 0
    async with session_scope() as s:
        if (await autopilot.trust(s)).of("censored_audio") == "off":
            return 0
        # Pick open `censored_audio` proposals with fewest checked candidates so every track gets a fair pass.
        checked_sub = (
            select(CandidateCheck.track_id, func.count(CandidateCheck.id).label("cnt"))
            .group_by(CandidateCheck.track_id)
            .subquery()
        )
        rows = (await s.execute(
            select(TidyProposal.id)
            .outerjoin(checked_sub, checked_sub.c.track_id == TidyProposal.subject_id)
            .where(
                TidyProposal.kind == "censored_audio",
                TidyProposal.state == "open",
                func.coalesce(checked_sub.c.cnt, 0) < MAX_CANDIDATES_PER_TRACK,
            )
            .order_by(func.coalesce(checked_sub.c.cnt, 0).asc(), TidyProposal.id.desc())
            .limit(limit)
        )).scalars().all()
    if not rows:
        return 0

    total = 0
    async with embedder.EmbedderClient() as client:
        for pid in rows:
            n_checked, _ = await check_track_proposal(int(pid), client=client)
            total += n_checked
    return total


async def loop() -> None:
    """Gentle background loop hunting for uncensored replacements for `censored_audio` tracks."""
    await asyncio.sleep(90)
    down_logged = False
    while True:
        delay = 600
        try:
            n = await process_batch()
            down_logged = False
            if n > 0:
                delay = 30
        except embedder.EmbedderDown as e:
            if not down_logged:
                log.info("uncensor: embedder unavailable (%s); will retry later", e)
                down_logged = True
            delay = 300
        except (OSError, RuntimeError, ValueError, SQLAlchemyError):
            log.exception("uncensor loop failed")
            delay = 300
        await asyncio.sleep(delay)
