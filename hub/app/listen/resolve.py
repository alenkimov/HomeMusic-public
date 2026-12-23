"""Picking the file of a ref: in memory, remembered or found now — the catalog's meta, the sources asked, the
first that opens."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Coroutine
from dataclasses import replace
from typing import Any

import httpx
from sqlalchemy import select

from app.catalog import corrections
from app.catalog.cache import cache_delete, cache_get, cache_set
from app.catalog.models import CATALOGS, CatalogNotFound, CatalogTrack, split_ref
from app.catalog.yandex import cis_release, russian_original
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS, explain, service_of_ref
from app.jobs.download_meta import complete_meta, meta_from_catalog, query_from_track
from app.jobs.source_search import MAX_TRIES_PER_PROVIDER, search_provider
from app.library.recognize import names_of
from app.library.tracks import by_ref
from app.listen.copies import _predownload, _same_file, _uses_local_copy
from app.listen.remembered import _library_file, _remembered, _save
from app.listen.state import (
    FIRST_AUDIO_S,
    KEEP_S,
    SEARCH_LIMIT,
    Choice,
    ListenError,
    RecordingUnavailable,
    _choices,
    _deferred,
    _inflight,
    _Job,
    _prune,
    _source_names,
    _spawn,
    open_stream,
)
from app.listen_picks import MISSING_RECORDING, pick_key
from app.matching.normalize import explicit_marker, is_russian_query
from app.matching.select import needs_uncensored, same_recording, trusted_original
from app.models.downloads import Upload
from app.models.library import Track, TrackFile
from app.net import Priority, priority_context
from app.providers.base import FILE_REF, Candidate, TrackQuery
from app.services import svc

log = logging.getLogger(__name__)


async def choose(ref: str, *, background: bool = False, stale: Choice | None = None) -> Choice:
    """The pick for `ref`: in memory, remembered or found now. Concurrent callers share one resolution, which
    also survives the caller going away (the next tap finds it ready). `background`: a prefetch, which yields to
    user requests (a user request joining it lifts it). `stale`: this pick did not open, find another."""
    hit = _choices.get(ref)
    if hit and hit is not stale and hit.fresh() and _usable(hit):
        hit.at = time.monotonic()
        return hit
    job = _inflight.get(ref)
    if job is None:
        prio = Priority(background)
        coro = _resolve(ref, probe=background or stale is not None, remembered=stale is None)
        job = _Job(asyncio.create_task(coro, context=priority_context(prio)), prio)
        _inflight[ref] = job

        def done(t: asyncio.Task[Choice], _ref: str = ref) -> None:
            _inflight.pop(_ref, None)
            if not t.cancelled():
                t.exception()  # retrieved here: nobody may be awaiting it any more

        job.task.add_done_callback(done)
    elif not background:
        job.prio.foreground()
    return await asyncio.shield(job.task)


def _usable(c: Choice) -> bool:
    # an owned file Navidrome hadn't scanned yet is looked up again: its song id makes ♥ work
    return c.path is None or (c.path.is_file() and bool(c.nd_song_id))


async def _resolve(ref: str, *, probe: bool, remembered: bool) -> Choice:
    """`probe`: sources one by one, each pick opened before it is taken (background, or a pick that failed);
    otherwise all sources at once and nothing opened (the stream opens it). `remembered`: a remembered pick
    may be used."""
    t0 = time.monotonic()
    if ref.startswith(UPLOAD_REF + ":"):
        return await _resolve_upload(ref)
    try:
        src, id_ = split_ref(ref)
    except ValueError as e:
        raise ListenError(400, "Неверная ссылка на трек") from e
    if src == FILE_REF:
        return await _resolve_file(ref, probe=probe, remembered=remembered)
    if src == "nd":
        return await _resolve_song(ref, id_)
    if src not in ("lib", *CATALOGS) or (src == "hm" and "hitmoz" not in svc.providers):
        raise ListenError(400, "Этот трек нельзя послушать")
    choice = await _remembered(ref) if remembered else None
    how = "remembered"
    if choice is not None and probe and choice.kind == "full" and not await _opens_bounded(choice):
        choice = None  # the remembered file is gone
    if choice is None:
        if not remembered:
            await cache_delete(pick_key(ref))
        try:
            choice = await (_resolve_hitmoz(ref, id_, probe) if src == "hm" else
                            _resolve_catalog(ref, probe, prefer_original=not remembered))
        except RecordingUnavailable:
            await cache_set(pick_key(ref), {"kind": MISSING_RECORDING}, MISSING_RECORDING_S)
            raise
        how = "probed" if probe else "searched"
        await _save(choice)
    _prune()
    _choices[ref] = choice
    what = choice.candidate.page_url if choice.candidate else choice.path
    log.info("listen %s: %s %s (%s, %.1f s)", ref, choice.kind, what, how, time.monotonic() - t0)
    return choice


async def _resolve_file(ref: str, *, probe: bool, remembered: bool) -> Choice:
    """A provider's file: nothing to pick, only to find it among the files the search showed."""
    if not remembered:  # it did not open: there is no other file to try
        raise ListenError(502, "Источник не отдаёт этот файл")
    choice = await _remembered(ref, library=False)
    if choice is None:
        raise ListenError(404, "Файл не найден: повторите поиск")
    if probe and not await _opens(choice):
        raise ListenError(502, "Источник не отдаёт этот файл")
    _choices[ref] = choice
    return choice


UPLOAD_REF = "up"  # "up:<upload>": a file brought to the Hub that is not in the library yet («Загрузить файлы»)


async def _resolve_upload(ref: str) -> Choice:
    """An uploaded file waiting to be brought in: it plays as it lies in staging."""

    ident = ref.split(":", 1)[1]
    async with session_scope() as s:
        u = await s.get(Upload, int(ident)) if ident.isdigit() else None
        found = (u.staging_path, u.probed_tags_json or {}, u.orig_name, u.duration_s) if u is not None and u.status == "uploaded" else None
    path = get_settings().staging_dir / found[0] if found else None
    if not found or path is None or not path.is_file():
        raise ListenError(404, "Этого файла уже нет среди загруженных")
    artist, title = names_of(found[1], found[2])
    return Choice(ref, "library", artist, title, round(found[3]) if found[3] else None, path=path)


async def _resolve_song(ref: str, song_id: str | None = None, *, track_id: int | None = None) -> Choice:
    """Play a library file, including one waiting for its Navidrome song ID."""
    async with session_scope() as s:
        if track_id is not None:
            t = await s.get(Track, track_id)
        else:
            t = (await s.execute(
                select(Track)
                .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
                .where(TrackFile.nd_song_id == song_id)
                .limit(1)
            )).scalar_one_or_none()
        found = (t.path, t.artist, t.title, t.duration_s, t.nd_song_id) if t else None
    path = get_settings().library_dir / found[0] if found else None
    if not found or not path or not path.is_file():
        raise ListenError(404, "Песни нет в библиотеке")
    choice = Choice(ref, "library", found[1], found[2], found[3], path=path, nd_song_id=found[4])
    _choices[ref] = choice
    return choice


async def _resolve_catalog(ref: str, probe: bool, *, prefer_original: bool = False) -> Choice:
    """Resolve audio for a Hub or catalog track using the library and download sources."""
    t0 = time.monotonic()
    async with session_scope() as s:
        track = await by_ref(s, ref)
        path = get_settings().library_dir / track.path if track and track.path else None
        if path and path.is_file():
            return Choice(ref, "library", track.artist, track.title, track.duration_s, path=path, nd_song_id=track.nd_song_id)
    recording = f"lib:{track.id}" if track else ref
    t = None
    if track and track.artist and track.title and track.title != track.ref:
        saved = track.catalog or {}
        record = track.ref or ref
        source, ident = split_ref(record)
        t = CatalogTrack.model_validate({
            **saved, "ref": record, "id": ident, "source": source if source in CATALOGS else "nd",
            "title": track.title, "artist": track.artist, "album_title": track.album,
            "album_artist": track.album_artist, "duration_s": track.duration_s, "isrc": track.isrc,
            "explicit": track.explicit,
        })
    if t is None or (not ref.startswith("lib:") and not (ref.startswith("dz:") and svc.deezer is None)):
        external = (track.ref if track else None) or ref
        try:
            t = await svc.track(external)
        except CatalogNotFound as e:
            if t is None:
                raise RecordingUnavailable("Трек не найден в каталоге") from e
        except EXTERNAL_ERRORS as e:
            if t is None:
                raise ListenError(502, str(explain(e, service_of_ref(external)))) from e

    async with session_scope() as s:
        t = (await corrections.tracks(s, [t]))[0]
    q = query_from_track(t)
    query = {**q.model_dump(), "catalog_ref": t.ref}
    # An owned song never waits for optional album/name metadata from external services.
    path, nd_song_id = await _library_file(query)
    if path:
        return Choice(ref, "library", q.artist, q.title, q.duration_s, path=path, nd_song_id=nd_song_id, query=query)

    # the same steps as handle_download_item: Cyrillic original, source order, ranking. A tap does not wait for
    # them before it searches: a name in Cyrillic already is searched as it is (the album's barcode the catalog is
    # asked for only tells a Latin name's country), and a Latin one is searched at once with the catalog's names
    # while its Cyrillic original is looked for — the search is kept if the original changes nothing
    steps = {"catalog": time.monotonic() - t0}
    spec: asyncio.Task[list[Candidate]] | None = None
    spec_trouble: list[str] = []

    if is_russian_query(q):
        pq = q
    else:
        if not probe:
            spec = asyncio.create_task(_search_all(ref, recording, svc.provider_order(q), q, spec_trouble))
        q0 = q
        try:
            meta = meta_from_catalog(t)
            if not ref.startswith("lib:"):
                meta = await asyncio.wait_for(complete_meta(meta), META_TIMEOUT_S)
        except TimeoutError:
            meta = {}
        try:
            q, pq = await asyncio.wait_for(russian_original(q, meta.get("upc")), NAME_TIMEOUT_S)
        except TimeoutError:
            pq = q.model_copy(update={"lang": "ru"}) if cis_release(meta.get("upc"), q.isrc) else q
        steps["names"] = time.monotonic() - t0
        if spec is not None and not (q == q0 and pq == q0):
            spec.cancel()  # the original changed the search: it is made again with it
            spec = None
    providers = svc.provider_order(pq)
    regular = {p.name for p in providers}
    fallback = [p for p in svc.provider_order(pq, for_download=True) if p.name not in regular]
    if not providers and not fallback:
        raise ListenError(502, "Нет доступных источников для поиска файла")

    def full(cands: list[Candidate]) -> Choice:
        return Choice(ref, "full", q.artist, q.title, q.duration_s or cands[0].duration_s, candidate=cands[0],
                      alternates=cands[1:], query=query, pquery=pq.model_dump(), recording=recording,
                      verified=cands[0].enriched)

    trouble: list[str] = []  # sources that failed, files that didn't open: "not found" may not be true
    if probe:
        for p in providers:
            cands = await _search(ref, p, pq, trouble, recording=recording)
            if prefer_original:
                cands = [cand for cand in cands if _same_recording(pq, cand)]
            if cands:
                for idx, cand in enumerate(cands[:3]):
                    choice = full([cand, *cands[:idx], *cands[idx + 1:]])
                    if await _opens_bounded(choice):
                        return choice
                trouble.append(f"{p.name}: файлы не открываются")
    else:
        if spec is not None:
            cands = await spec
            trouble.extend(spec_trouble)
        else:
            cands = await _search_all(ref, recording, providers, pq, trouble)
        steps["search"] = time.monotonic() - t0
        log.info("listen %s: picked in %s", ref, ", ".join(f"{k} {v:.1f} s" for k, v in steps.items()))
        if cands:
            return full(cands)

    # The download fallback may have a full recording even when the regular sources fail.
    for p in fallback:
        cands = await _search(ref, p, pq, trouble, timeout_s=FALLBACK_TIMEOUT_S, recording=recording)
        if prefer_original:
            cands = [cand for cand in cands if _same_recording(pq, cand)]
        if cands:
            if not probe:
                return full(cands)
            for idx, cand in enumerate(cands[:3]):
                choice = full([cand, *cands[:idx], *cands[idx + 1:]])
                if await _opens_bounded(choice):
                    return choice
            trouble.append(f"{p.name}: файлы не открываются")

    # A queued heart may have finished importing while these sources were being searched.
    path, nd_song_id = await _library_file(query)
    if path:
        return Choice(ref, "library", q.artist, q.title, q.duration_s, path=path, nd_song_id=nd_song_id, query=query)
    if trouble:
        raise ListenError(502, "Источники недоступны: " + "; ".join(trouble))
    raise RecordingUnavailable("Полная версия трека не найдена ни в одном источнике")


META_TIMEOUT_S = 1.5


NAME_TIMEOUT_S = 3.0


SEARCH_TIMEOUT_S = 6.0


FALLBACK_TIMEOUT_S = 8.0


# A YouTube file takes ~8 s to extract, then its URL may wait for an ad before the video (`ytdlp.MAX_AD_WAIT_S`)
OPEN_TIMEOUT_S = 25.0


async def _opens_bounded(choice: Choice) -> bool:
    try:
        return await asyncio.wait_for(_opens(choice), OPEN_TIMEOUT_S)
    except TimeoutError:
        return False


async def _search(ref: str, p, pq: TrackQuery, trouble: list[str], *, timeout_s: float | None = None,
                  recording: str | None = None) -> list[Candidate]:
    try:
        cands, err = await asyncio.wait_for(search_provider(p, pq, 0, limit=SEARCH_LIMIT, enrich_top_n=0),
                                          SEARCH_TIMEOUT_S if timeout_s is None else timeout_s)
    except TimeoutError:
        cands, err = [], f"{p.name}: превышено время ожидания поиска"
    if err:
        log.info("listen %s: %s", ref, err)
        trouble.append(err)
    tolerance = get_settings().cfg.matching.duration_tolerance_s
    matching = [c for c in cands if same_recording(pq, c, duration_tolerance_s=tolerance)]
    ready = [c for c in matching if not _deferred(recording, c)]
    if matching and not ready:
        trouble.append(f"{p.name}: найденные файлы временно недоступны")
    return ready[:MAX_TRIES_PER_PROVIDER]


async def _search_all(ref: str, recording: str, providers: list, pq: TrackQuery, trouble: list[str]) -> list[Candidate]:
    """Return the preferred source promptly and retain other results for later failures."""
    tasks = [asyncio.create_task(_search(ref, p, pq, trouble, recording=recording)) for p in providers]
    retained = False
    try:
        for t in tasks:
            if cands := await t:
                if recording not in _source_lookups:
                    retained = True
                    _start_source_lookup(recording, _finish_source_search(recording, pq, tasks))
                return cands
        return []
    finally:
        if not retained:
            for t in tasks:
                t.cancel()


_source_lookups: dict[str, asyncio.Task] = {}


def _start_source_lookup(recording: str, work: Coroutine[Any, Any, None]) -> None:
    task = _spawn(work, background=True)
    _source_lookups[recording] = task
    task.add_done_callback(lambda _: _source_lookups.pop(recording, None))


def _ensure_sources(choice: Choice) -> None:
    recording = choice.recording
    if recording and choice.pquery and choice.candidate and recording not in _source_lookups and not choice.sources_checked:
        choice.sources_checked = True
        _start_source_lookup(recording, _look_up_other_sources(choice, recording, choice.candidate))


async def _look_up_other_sources(choice: Choice, recording: str, primary: Candidate) -> None:
    query = TrackQuery.model_validate(choice.pquery)
    saved = await cache_get(f"listen-sources:{recording}")
    if saved is not None:
        if not any(entry["provider"] == primary.provider and entry["provider_id"] == primary.provider_id
                   for entry in saved) and _same_recording(query, primary):
            await _remember_sources(recording, query, [primary, *choice.alternates])
        return
    trouble: list[str] = []
    other = [p for p in svc.provider_order(query) if p.name != primary.provider]
    results = await asyncio.gather(*(_search(choice.ref, p, query, trouble, recording=recording) for p in other))
    await _remember_sources(recording, query, [primary, *choice.alternates, *(c for group in results for c in group)])


def _same_recording(query: TrackQuery, candidate: Candidate) -> bool:
    """Require close duration (when both sides report one) and matching normalized credits, title and edition."""
    cfg = get_settings().cfg.matching
    if not same_recording(query, candidate, duration_tolerance_s=cfg.duration_tolerance_s):
        return False
    explicit = candidate.explicit if candidate.explicit is not None else explicit_marker(candidate.title)
    if query.explicit is not None and explicit is not None and query.explicit != explicit:
        return False
    return not needs_uncensored(query) or trusted_original(candidate, cfg)


async def _finish_source_search(recording: str, query: TrackQuery, tasks: list[asyncio.Task[list[Candidate]]]) -> None:
    found = await asyncio.gather(*tasks)
    await _remember_sources(recording, query, [cand for group in found for cand in group])


async def _remember_sources(recording: str, query: TrackQuery, results: list[Candidate]) -> None:
    candidates = [cand for cand in results if _same_recording(query, cand)]
    key = f"listen-sources:{recording}"
    old = await cache_get(key) or []
    searched = {cand.provider for cand in candidates}
    await cache_set(key, [cand.model_dump(mode="json") for cand in candidates]
                    + [entry for entry in old if entry.get("provider") not in searched], KEEP_S)


async def _backup_choice(choice: Choice) -> Choice | None:
    if choice.recording is None or not choice.pquery:
        return None
    if task := _source_lookups.get(choice.recording):
        try:
            await asyncio.shield(task)
        except (*EXTERNAL_ERRORS, ValueError) as e:
            log.debug("listen %s: cached alternatives failed: %r", choice.ref, e)
    query = TrackQuery.model_validate(choice.pquery)
    current = _choices.get(choice.ref)
    if current is not None and current is not choice:
        return current  # another request already picked a new file for this ref
    saved = await cache_get(f"listen-sources:{choice.recording}") or []
    candidates = [*choice.alternates, *(Candidate.model_validate(entry) for entry in saved)]
    order = _source_names(choice.pquery)
    for provider in order:
        for cand in candidates:
            if (cand.provider != provider or _same_file(cand, choice.candidate)
                    or _deferred(choice.recording, cand) or not _same_recording(query, cand)):
                continue
            current = _choices.get(choice.ref)
            if current is not None and current is not choice:
                return current
            next_choice = replace(choice, candidate=cand, alternates=[], source=None, local=None, heard=False,
                                  verified=cand.enriched, checking=None, sources_checked=False, at=time.monotonic())
            _choices[choice.ref] = next_choice
            return next_choice
    return None


async def _resolve_hitmoz(ref: str, id_: str, probe: bool) -> Choice:
    """hitmoz catalog track (Deezer was unavailable): the ref is the hitmoz song itself."""
    cand = Candidate(provider="hitmoz", provider_id=id_, artist="", title="", page_url=f"/song/{id_}")
    try:
        cand = await svc.providers["hitmoz"].enrich(cand)
    except EXTERNAL_ERRORS as e:
        raise ListenError(502, f"hitmoz: {e}") from e
    choice = Choice(ref, "full", "", str(cand.extra.get("full_title") or ""), cand.duration_s, candidate=cand,
                    verified=True)
    if probe and not await _opens(choice):
        raise ListenError(404, "Файл трека недоступен")
    return choice


async def _opens(choice: Choice) -> bool:
    """Ask the upstream for one byte: a dead link or an HTML page instead of audio moves on to the next file. A
    source without plain HTTP audio: download the copy that will play."""
    if _uses_local_copy(choice):
        try:
            await _predownload(choice)
        except EXTERNAL_ERRORS as e:
            log.info("listen %s: no local copy: %s", choice.ref, e)
            return False
        return True
    try:
        resp, _ = await open_stream(choice, PROBE_RANGE)
    except EXTERNAL_ERRORS as e:
        log.info("listen %s: %s does not open: %s", choice.ref,
                 choice.candidate.page_url if choice.candidate else choice.kind, e)
        return False
    try:
        if resp.status_code not in (200, 206):
            return False
        return bool(await asyncio.wait_for(anext(resp.aiter_raw(), b""), FIRST_AUDIO_S))
    except (TimeoutError, httpx.HTTPError):
        return False
    finally:
        await resp.aclose()


MISSING_RECORDING_S = 1800


PROBE_RANGE = "bytes=0-0"
