"""Prepare, compare and select a file for an existing library track."""

from __future__ import annotations

import asyncio
import logging
import math
import re
import shutil
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from mutagen import MutagenError
from pydantic import Field
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app import listen, uncensor_audio
from app.api.quality import _cover
from app.api.schemas.common import OkOut
from app.auth import ensure_perm, require_perm
from app.catalog.models import CatalogNotFound
from app.catalog.track_records import remembered_track
from app.config import get_settings
from app.covers import fetch_cover
from app.db import get_session
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.identity.recordings import SAME_AUDIO
from app.imports import review
from app.imports.core import reconcile_filed
from app.jobs.download_items import item_links, item_out
from app.jobs.queue import notify
from app.jobs.scan_schedule import enqueue_scan
from app.library import acoustic, probe, tagger, upgrade, verify, vocal_candidates
from app.library.catalog_tracks import of_catalog
from app.library.files import main_of
from app.library.importer import TrackAlreadyFiled, cleanup_dir, copy_limited, staging_dir_for
from app.library.layout import library_abs
from app.library.tracks import by_ref
from app.listen import ahead, copies, state
from app.matching.select import needs_uncensored, trusted_original
from app.models.accounts import User
from app.models.library import Track
from app.providers.base import Candidate, TrackQuery, file_ref
from app.providers.page_links import candidate_from_url
from app.schema import Schema
from app.services import svc

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/quality/track", tags=["file picker"])
_UPLOAD_REF = re.compile(r"upload:([0-9a-f]{32}\.[a-z0-9]+)\Z")
_take_lock = asyncio.Lock()


class CandidateCheckOut(Schema):
    verdict: str
    likeness: float | None = None
    censor_count: int = 0
    detail: str = ""
    checked_at: str
    lyrics_verdict: vocal_candidates.LyricsVerdict | None = None
    lyrics_match: float | None = None
    vocal_ratio: float | None = None


class FindFileTrackOut(Schema):
    track_id: int
    file_uid: str | None
    title: str
    artist: str
    duration_s: int | None = None
    cover_url: str | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    source: str | None = None
    checked: dict[str, CandidateCheckOut] = {}


class PickIn(Schema):
    ref: str | None = Field(default=None, max_length=300)
    url: str | None = Field(default=None, max_length=2048)


class TargetIn(Schema):
    ref: str = Field(pattern=r"^(dz|ym|sp|am|hm|mb):[^:]+$", max_length=100)


class CompareIn(Schema):
    ref: str = Field(max_length=300)
    baseline_ref: str | None = Field(default=None, max_length=300)
    expected_file_uid: str | None = Field(default=None, max_length=36)


class TakeIn(Schema):
    ref: str = Field(max_length=300)
    expected_file_uid: str | None = Field(max_length=36)
    sure: bool = False
    import_review_id: int | None = None


class PickOut(Schema):
    ref: str
    title: str
    artist: str
    provider: str
    cover_url: str | None = None
    page_url: str | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    duration_s: int


class ComparisonOut(Schema):
    likeness: float | None
    verdict: str
    gaps: list[acoustic.FileGap]
    peaks: dict[str, list[int]]
    length: dict[str, float]


class AnalyzeIn(Schema):
    refs: list[str] = Field(min_length=1, max_length=6)


class AnalyzedCandidateOut(Schema):
    ref: str
    prepared: PickOut
    cluster: str
    cluster_size: int
    recommended: bool
    matches_preview: bool | None = None
    preview_sim: float | None = None
    like_current: float | None = None
    verdict_current: str | None = None
    censored_gaps: int = 0
    note: str = ""
    lyrics_verdict: vocal_candidates.LyricsVerdict | None = None
    lyrics_match: float | None = None
    vocal_ratio: float | None = None


class AnalyzeOut(Schema):
    has_preview: bool
    recommended_ref: str | None = None
    items: dict[str, AnalyzedCandidateOut]
    failed: list[str] = []


async def _track(s: AsyncSession, track_id: int) -> Track:
    track = await s.get(Track, track_id)
    if track is None:
        raise HTTPException(404, "Трек не найден")
    return track


class TrackPeaksOut(Schema):
    """Loudness bars along the track's main file, and its length in seconds."""

    peaks: list[int]
    length: float | None = None


class TrackIdOut(Schema):
    track_id: int


@router.post("/resolve")
async def resolve_target(body: TargetIn, user: User = Depends(require_perm("manage_files")),
                         s: AsyncSession = Depends(get_session, scope="function")) -> TrackIdOut:
    if (existing := await by_ref(s, body.ref)) is not None and existing.artist:
        return TrackIdOut(track_id=existing.id)
    user_id = user.id
    await s.commit()
    try:
        catalog = await remembered_track(body.ref) or await svc.track(body.ref)
    except CatalogNotFound as exc:
        raise HTTPException(404, "Запись в каталоге не найдена") from exc
    except EXTERNAL_ERRORS as exc:
        raise HTTPException(502, "Не удалось открыть запись в каталоге") from exc
    try:
        track = await of_catalog(s, catalog, user_id=user_id)
        await s.commit()
    except IntegrityError:
        await s.rollback()
        track = await by_ref(s, catalog.ref)
        if track is None:
            raise
    return TrackIdOut(track_id=track.id)


@router.get("/{track_id}", response_model=FindFileTrackOut)
async def track_file(track_id: int, user: User = Depends(require_perm("manage_files")),
                     s: AsyncSession = Depends(get_session, scope="function")):
    track = await _track(s, track_id)
    file = await main_of(s, track_id)
    checks = await uncensor_audio.checks_for_track(s, track_id)
    checked: dict[str, CandidateCheckOut] = {}
    for c in checks:
        badge = vocal_candidates.parse_check_vocal(c)
        checked[c.ref] = CandidateCheckOut(
            verdict=c.verdict,
            likeness=c.likeness,
            censor_count=c.censor_count,
            detail=c.detail,
            checked_at=c.checked_at.isoformat(),
            lyrics_verdict=badge.lyrics_verdict,
            lyrics_match=badge.lyrics_match,
            vocal_ratio=badge.vocal_ratio,
        )
    return FindFileTrackOut(track_id=track_id, file_uid=file.uid if file else None, title=track.title, artist=track.artist,
                        duration_s=track.duration_s, cover_url=_cover(track), codec=file.codec if file else None,
                        bitrate_kbps=file.bitrate_kbps if file else None, source=file.source if file else None,
                        checked=checked)


def _upload_path(user_id: int, track_id: int, ref: str) -> Path | None:
    match = _UPLOAD_REF.fullmatch(ref)
    return get_settings().staging_dir / "uploads" / "file-picker" / str(user_id) / str(track_id) / match[1] if match else None


def _prepared_file(user_id: int, track_id: int, ref: str) -> copies.PreparedAudio:
    if (path := _upload_path(user_id, track_id, ref)) is not None and path.is_file():
        return copies.PreparedAudio(path, path.suffix)
    if state.is_file_ref(ref) and (audio := copies.prepared_file(ref)) is not None:
        return audio
    raise HTTPException(410, "Временной копии нет. Подготовьте файл заново.")


async def _audio_file(audio: copies.PreparedAudio, start: float | None, end: float | None) -> FileResponse:
    headers = {"Cache-Control": "no-store"}
    if not audio.path.is_file():
        raise HTTPException(404, "Файла нет")
    if start is None and end is None:
        return FileResponse(audio.path, media_type=ahead.local_media_type(Path("audio" + audio.suffix)), headers=headers)
    if (start is None or end is None or not math.isfinite(start) or not math.isfinite(end)
            or not 0 <= start < end or end - start > acoustic.WHOLE_S + 2):
        raise HTTPException(400, "Неверные границы отрывка")
    folder = Path(mkdtemp(dir=staging_dir_for("uploads", "file-excerpts")))
    dest = folder / "excerpt.wav"
    ready = False
    try:
        await probe.write_audio_excerpt(audio.path, dest, start, end)
        if dest.stat().st_size <= 78:
            raise probe.ProbeError("empty excerpt")
        ready = True
    except (probe.ProbeError, TimeoutError) as exc:
        raise HTTPException(422, "Не удалось воспроизвести отрывок") from exc
    finally:
        if not ready:
            cleanup_dir(folder)
    return FileResponse(dest, media_type="audio/wav", headers=headers, background=BackgroundTask(cleanup_dir, folder))


@router.get("/{track_id}/peaks", response_model=TrackPeaksOut)
async def track_peaks(track_id: int, file_uid: str | None = None, user: User = Depends(require_perm("manage_files")),
                      s: AsyncSession = Depends(get_session, scope="function")) -> TrackPeaksOut:
    """Loudness bars of the track's main file, so cards can draw a waveform with clickable markers."""
    track = await _track(s, track_id)
    file = await main_of(s, track_id)
    if file is None or (file_uid is not None and file.uid != file_uid):
        raise HTTPException(404, "Файл трека изменился")
    path = library_abs(file.path)
    duration_fallback = float(track.duration_s) if track.duration_s else None
    await s.commit()
    bars = await upgrade.peaks(path)
    length = duration_fallback
    try:
        info = await probe.probe(path)
        if info.duration_s:
            length = float(info.duration_s)
    except (probe.ProbeError, TimeoutError, OSError) as exc:
        log.debug("track peaks probe fallback for track %s: %r", track_id, exc)
    return TrackPeaksOut(peaks=bars, length=length)


@router.get("/{track_id}/audio", response_class=FileResponse)
async def track_audio(track_id: int, start: float | None = None, end: float | None = None,
                      file_uid: str | None = None, user: User = Depends(require_perm("manage_files")),
                      s: AsyncSession = Depends(get_session, scope="function")):
    file = await main_of(s, track_id)
    if file is None or (file_uid is not None and file.uid != file_uid):
        raise HTTPException(404, "Файл трека изменился")
    path = library_abs(file.path)
    await s.commit()
    return await _audio_file(copies.PreparedAudio(path, path.suffix), start, end)


@router.get("/{track_id}/picked/audio", response_class=FileResponse)
async def picked_audio(track_id: int, ref: str, start: float | None = None, end: float | None = None,
                       user: User = Depends(require_perm("manage_files"))):
    return await _audio_file(_prepared_file(user.id, track_id, ref), start, end)


async def _candidate(ref: str) -> Candidate:
    candidate = await listen.file_candidate(ref) if state.is_file_ref(ref) else None
    if candidate is None:
        raise HTTPException(404, "Файл не найден: повторите поиск")
    return candidate


async def _probe_audio(path: Path) -> probe.ProbeInfo:
    try:
        info = await probe.probe(path)
        if not info.duration_s:
            raise probe.ProbeError("empty audio")
        return info
    except (probe.ProbeError, TimeoutError) as exc:
        raise HTTPException(422, "Не удалось прочитать аудиофайл") from exc


def _file_out(ref: str, cand: Candidate, info: probe.ProbeInfo) -> PickOut:
    return PickOut(ref=ref, title=cand.title, artist=cand.artist, provider=cand.provider, cover_url=cand.cover_url,
                   page_url=cand.page_url or None, codec=info.codec, bitrate_kbps=info.bitrate_kbps,
                   duration_s=round(info.duration_s))


@router.post("/{track_id}/prepare", response_model=PickOut)
async def prepare(track_id: int, body: PickIn, user: User = Depends(require_perm("manage_files")),
                  s: AsyncSession = Depends(get_session, scope="function")):
    track = await _track(s, track_id)
    query = TrackQuery(artist=track.artist, title=track.title)
    await s.commit()
    if body.url:
        cand = await candidate_from_url(body.url, query)
    elif body.ref:
        cand = await _candidate(body.ref)
    else:
        raise HTTPException(400, "Не указан файл")
    try:
        audio = await copies.prepare_file(cand)
    except state.ListenError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return _file_out(file_ref(cand.provider, cand.provider_id), cand, await _probe_audio(audio.path))


@router.post("/{track_id}/upload", response_model=PickOut)
async def upload_pick(track_id: int, file: UploadFile = File(...), user: User = Depends(require_perm("manage_files")),
                      s: AsyncSession = Depends(get_session, scope="function")):
    ensure_perm(user, "upload_public")
    track = await _track(s, track_id)
    artist = track.artist
    await s.commit()
    cfg = get_settings().cfg.uploads
    name = Path((file.filename or "").replace("\\", "/")).name
    ext = Path(name).suffix.lstrip(".").lower()
    if ext not in cfg.extensions:
        raise HTTPException(415, "Формат не поддерживается")
    ref = f"upload:{uuid.uuid4().hex}.{ext}"
    path = _upload_path(user.id, track_id, ref)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    ready = False
    try:
        await asyncio.to_thread(copy_limited, file.file, path, cfg.max_file_mb * 1024 * 1024)
        info = await _probe_audio(path)
        ready = True
    except ValueError as exc:
        raise HTTPException(413, f"Файл больше {cfg.max_file_mb} МБ") from exc
    finally:
        if not ready:
            path.unlink(missing_ok=True)
    return _file_out(ref, Candidate(provider="upload", provider_id=ref, title=name, artist=artist, page_url=""), info)


async def _likeness(mine: Path, other: Path) -> float | None:
    a, b = await asyncio.gather(acoustic.of_file(mine), acoustic.of_file(other))
    return round(await asyncio.to_thread(acoustic.likeness, a[0], b[0]), 3) if a and b else None


def _verdict(alike: float | None) -> str:
    if alike is None:
        return "unknown"
    return "same" if alike >= SAME_AUDIO else "alike" if alike >= acoustic.ALIKE else "other"


async def _attachment_cover(path: Path, *urls: str | None) -> bytes | None:
    """An attached recording's picture, ready to use if the library has no cover."""
    try:
        if embedded := await asyncio.to_thread(tagger.read_cover, path):
            return await asyncio.to_thread(tagger.prepare_cover, embedded)
    except (MutagenError, OSError, ValueError) as e:
        log.debug("file_picker: embedded cover unreadable for %s: %r", path.name, e)
    for url in dict.fromkeys(u for u in urls if u):
        try:
            if image := await asyncio.wait_for(fetch_cover(url), 6):
                return await asyncio.to_thread(tagger.prepare_cover, image)
        except (TimeoutError, OSError, ValueError) as e:
            log.debug("file_picker: cover fetch %s failed: %r", url, e)
            continue
    return None


@router.post("/{track_id}/compare", response_model=ComparisonOut)
async def compare(track_id: int, body: CompareIn, user: User = Depends(require_perm("manage_files")),
                  s: AsyncSession = Depends(get_session, scope="function")):
    await _track(s, track_id)
    other = _prepared_file(user.id, track_id, body.ref).path
    if body.baseline_ref:
        mine = _prepared_file(user.id, track_id, body.baseline_ref).path
    else:
        file = await main_of(s, track_id)
        if file is None:
            raise HTTPException(400, "Выберите основной файл")
        if body.expected_file_uid is not None and body.expected_file_uid != file.uid:
            raise HTTPException(409, "Файл трека уже изменился. Откройте окно заново.")
        mine = library_abs(file.path)
    await s.commit()
    if mine == other:
        raise HTTPException(400, "Выберите два разных файла")
    a, b, peaks_a, peaks_b, alike = await asyncio.gather(
        _probe_audio(mine), _probe_audio(other), upgrade.peaks(mine), upgrade.peaks(other), _likeness(mine, other))
    verdict = _verdict(alike)
    gaps = await acoustic.differences(mine, other) if verdict == "same" else []
    return ComparisonOut(likeness=alike, verdict=verdict, gaps=gaps, peaks={"mine": peaks_a, "other": peaks_b},
                         length={"mine": a.duration_s, "other": b.duration_s})


@router.post("/{track_id}/analyze", response_model=AnalyzeOut)
async def analyze_candidates_endpoint(track_id: int, body: AnalyzeIn, user: User = Depends(require_perm("manage_files")),
                                      s: AsyncSession = Depends(get_session, scope="function")):
    """Prepare up to 6 candidates, compare them against the catalog 30s preview and each other, cluster identical
    recordings, detect censor-cut loudness gaps inside clusters, verify cluster vocals against track lyrics via GPU,
    and pick the Hub's recommended candidate."""
    track = await _track(s, track_id)
    current_file = await main_of(s, track_id)
    current_path = library_abs(current_file.path) if current_file is not None else None
    track_ref = track.ref
    track_isrc = track.isrc
    track_duration_s = track.duration_s
    catalog_preview = (track.catalog or {}).get("preview_url") if isinstance(track.catalog, dict) else None
    query = TrackQuery(artist=track.artist, title=track.title, duration_s=track.duration_s,
                       isrc=track.isrc, explicit=track.explicit)
    refs = list(dict.fromkeys(body.refs))[:6]
    lyrics_target = await vocal_candidates.load_track_lyrics_target(s, track_id)
    cached_probes = await vocal_candidates.load_cached_checks(s, track_id, refs)
    await s.commit()

    gate = asyncio.Semaphore(3)
    mcfg = get_settings().cfg.matching

    async def prepare_one(ref: str) -> tuple[str, Candidate, copies.PreparedAudio, probe.ProbeInfo] | None:
        async with gate:
            try:
                cand = await _candidate(ref)
                audio = await copies.prepare_file(cand)
                info = await _probe_audio(audio.path)
                return (ref, cand, audio, info)
            except (HTTPException, state.ListenError, probe.ProbeError, OSError, TimeoutError, ValueError) as exc:
                log.debug("file_picker: analyze failed for %s: %r", ref, exc)
                return None

    preview_task = asyncio.create_task(verify.fetch_preview_ref(
        ref=track_ref,
        preview_url=catalog_preview if isinstance(catalog_preview, str) else None,
        isrc=track_isrc,
    ))
    prepared_list = await asyncio.gather(*(prepare_one(ref) for ref in refs))
    preview = await preview_task

    ready_items = [item for item in prepared_list if item is not None]
    failed = [ref for ref, item in zip(refs, prepared_list, strict=True) if item is None]
    if not ready_items:
        return AnalyzeOut(has_preview=preview is not None, recommended_ref=None, items={}, failed=failed)

    samples = [
        verify.CandidateSample(
            key=ref,
            path=audio.path,
            bitrate_kbps=info.bitrate_kbps or cand.bitrate_kbps,
            codec=info.codec,
            duration_s=info.duration_s,
            meta_score=cand.score,
            trusted_uncensored=trusted_original(cand, mcfg),
        )
        for ref, cand, audio, info in ready_items
    ]
    guard = needs_uncensored(query)
    verified = await verify.analyze_candidates(
        samples,
        preview=preview,
        current_path=current_path,
        guard_uncensored=guard,
    )
    paths_by_key = {ref: audio.path for ref, _cand, audio, _info in ready_items}
    probes = await vocal_candidates.probe_clusters_against_lyrics(
        verified,
        paths_by_key,
        lyrics_target,
        expected_duration_s=track_duration_s,
        cached_by_key=cached_probes,
    )
    if probes:
        verified = vocal_candidates.apply_lyrics_probes(
            verified, samples, probes, has_preview=preview is not None, guard_uncensored=guard,
        )
        meta_by_key = {
            ref: vocal_candidates.CandidateMeta(
                provider=cand.provider,
                title=cand.title,
                artist=cand.artist,
                duration_s=round(info.duration_s) if info.duration_s else cand.duration_s,
                codec=info.codec,
                bitrate_kbps=info.bitrate_kbps or cand.bitrate_kbps,
            )
            for ref, cand, _audio, info in ready_items
        }
        try:
            await vocal_candidates.persist_candidate_probes(s, track_id, verified, probes, meta_by_key)
            await s.commit()
        except SQLAlchemyError as exc:
            await s.rollback()
            log.debug("file_picker: failed persisting candidate vocal probes for %s: %r", track_id, exc)
    by_ref_ready = {ref: (cand, info) for ref, cand, _audio, info in ready_items}
    out_items: dict[str, AnalyzedCandidateOut] = {}
    recommended_ref: str | None = None
    for v in verified:
        cand, info = by_ref_ready[v.key]
        probe_res = probes.get(v.key)
        if v.recommended:
            recommended_ref = v.key
        out_items[v.key] = AnalyzedCandidateOut(
            ref=v.key,
            prepared=_file_out(v.key, cand, info),
            cluster=v.cluster,
            cluster_size=v.cluster_size,
            recommended=v.recommended,
            matches_preview=v.matches_preview,
            preview_sim=v.preview_sim,
            like_current=v.like_current,
            verdict_current=v.verdict_current,
            censored_gaps=v.censored_gaps,
            note=v.note,
            lyrics_verdict=probe_res.lyrics_verdict if probe_res is not None else None,
            lyrics_match=probe_res.lyrics_match if probe_res is not None else None,
            vocal_ratio=probe_res.vocal_ratio if probe_res is not None else None,
        )
    return AnalyzeOut(has_preview=preview is not None, recommended_ref=recommended_ref, items=out_items, failed=failed)


@router.post("/{track_id}/take")
async def take(track_id: int, body: TakeIn, user: User = Depends(require_perm("manage_files")),
               s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    track = await _track(s, track_id)
    user_id = user.id
    audio = _prepared_file(user_id, track_id, body.ref)
    source_cover = None
    if body.ref.startswith("upload:"):
        provider, page_url = "upload", None
    else:
        cand = await _candidate(body.ref)
        provider, page_url = cand.provider, cand.page_url
        source_cover = cand.cover_url
    catalog_cover = (track.catalog or {}).get("cover_url")
    await s.commit()
    root = get_settings().staging_dir
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="replace-", dir=root) as folder:
        try:
            if provider == "upload":
                path = Path(folder) / ("audio" + audio.suffix)
                await asyncio.to_thread(shutil.copyfile, audio.path, path)
            else:
                path = await copies.stage_prepared_file(body.ref, Path(folder))
        except FileNotFoundError as exc:
            raise HTTPException(410, "Временной копии нет. Загрузите файл ещё раз.") from exc
        except state.ListenError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        info = await _probe_audio(path)
        fallback_cover = None
        if body.expected_file_uid is None and not track.cover_key:
            fallback_cover = await _attachment_cover(path, source_cover, catalog_cover)
        async with _take_lock:
            file = await main_of(s, track_id)
            if (file.uid if file else None) != body.expected_file_uid:
                raise HTTPException(409, "Файл трека уже изменился. Откройте окно заново.")
            if file is not None:
                alike = await _likeness(library_abs(file.path), path)
                if _verdict(alike) != "same" and not body.sure:
                    raise HTTPException(409, {"likeness": alike, "verdict": _verdict(alike)})
                try:
                    await upgrade.take_picked(
                        s, user_id, track, path, codec=info.codec, bitrate_kbps=info.bitrate_kbps,
                        provider=provider, source_url=page_url, duration_s=info.duration_s,
                        likeness=alike, expected_file_uid=file.uid,
                    )
                except TrackAlreadyFiled as exc:
                    raise HTTPException(409, "Файл трека уже изменился. Откройте окно заново.") from exc
            else:
                try:
                    await upgrade.put(
                        s, track_id, path, user_id=user_id, codec=info.codec, bitrate_kbps=info.bitrate_kbps,
                        provider=provider, source_url=page_url, duration_s=info.duration_s,
                        attach=True, fallback_cover=fallback_cover,
                    )
                except TrackAlreadyFiled as exc:
                    raise HTTPException(409, "У трека уже появился файл. Откройте окно заново.") from exc
            resolved = await reconcile_filed(s, track_id=track_id)
            links = await item_links(s, resolved)
            if body.import_review_id is not None:
                await review.acknowledge(s, user_id, body.import_review_id, track_id=track_id)
            await enqueue_scan(s)
            await s.commit()
    notify()
    for item in resolved:
        bus.publish(item.user_id, "download", item_out(item, links=links[item.id]).model_dump(mode="json"))
    bus.publish(user_id, "library", {"kind": "imported", "track_id": track_id})
    if body.expected_file_uid is not None:
        bus.broadcast("tidy", {"kind": "answered"})
    elif body.import_review_id is not None:
        bus.publish(user_id, "tidy", {"kind": "answered"})
    await listen.forget(f"lib:{track_id}")
    if track.ref:
        await listen.forget(track.ref)
    return OkOut()
