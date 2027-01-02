"""Download pipeline (PLAN 8.3, 8.4): catalog meta → dedupe → providers → fetch → postcheck → tag → import.

Job kinds:
- `expand_batch`  — album/artist/track refs → download items
- `download_item` — one track end to end, ends in `importing` (or `done` if already owned)
- `nd_scan`       — coalesced Navidrome scan, links nd_song_id, completes items, fills playlists (`app.jobs.nd_scan`)
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections
from app.catalog.asking import SourceState
from app.catalog.yandex import russian_original
from app.config import get_settings
from app.covers import fetch_cover
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.jobs.download_covers import owe_cover
from app.jobs.download_items import (
    IN_WORK,
    MAX_SHOWN,
    MAX_SHOWN_REUPLOADS,
    MAYBE_CENSORED,
    ORIGINS,
    _mmss,
    files_word,
    step,
    update_item,
)
from app.jobs.download_meta import (
    complete_meta,
    meta_from_catalog,
    parse_date,
    query_from_track,
    resolve_catalog_meta,
    resolve_catalog_track,
)
from app.jobs.nd_scan import imports_done
from app.jobs.queue import enqueue, handler, notify, on_final_failure, on_retry
from app.jobs.scan_schedule import enqueue_scan
from app.jobs.source_search import MAX_TRIES_PER_PROVIDER, search_provider
from app.library import acoustic, probe, upgrade, verify
from app.library import tracks as registry
from app.library.files import main_of
from app.library.importer import ImportSpec, cleanup_dir, import_file, staging_dir_for
from app.library.owned import find_owned
from app.library.tracks import has_file
from app.listen import copies, forget, listened_candidate, state
from app.matching.select import (
    classify,
    needs_uncensored,
    rank_candidates,
    same_recording,
    trusted_original,
)
from app.models.downloads import DownloadBatch, DownloadItem
from app.models.imports import ImportItem
from app.models.library import Album, Track
from app.models.playlists import Playlist
from app.models.system import Job
from app.playlists_mirror import enqueue_mirror
from app.providers.base import Candidate, Provider, TrackQuery
from app.services import svc

log = logging.getLogger(__name__)

FAST_PROVIDERS = frozenset({"yandex", "hitmoz", "hitmos_fm"})
HEDGE_DELAY_S = 1.5
PoolExtras = dict[Path, tuple[bytes | None, probe.LoudnessInfo | None]]
PreviewGetter = Callable[[], Awaitable[verify.PreviewRef | None]]


async def filed(s: AsyncSession, item: DownloadItem) -> bool:
    """The download's file is in the library and only Navidrome is waited for (`handle_scan` finishes it). An item
    left `importing` with no file is one whose filing failed: it is downloaded again."""
    return item.status == "importing" and bool(item.track_id) and await has_file(s, item.track_id)


async def interrupted(s: AsyncSession, item: DownloadItem) -> bool:
    """The item shows a step of a download that no longer runs (a filed one only waits for Navidrome)."""
    return item.status in IN_WORK and not await filed(s, item)


async def recover_interrupted() -> int:
    """Called at startup, once no job runs: downloads left mid-way go back to the queue — with a job, when none is
    waiting for them (a failed filing the attempt after it took for filed)."""
    async with session_scope() as s:
        waiting = {int((j.payload_json or {}).get("item_id") or 0) for j in (await s.execute(
            select(Job).where(Job.kind == "download_item", Job.status.in_(("queued", "running"))))).scalars()}
        n = 0
        for item in (await s.execute(select(DownloadItem).where(DownloadItem.status.in_(IN_WORK)))).scalars():
            if not await interrupted(s, item):
                continue
            item.status, item.progress = "queued", 0
            n += 1
            if item.id in waiting:
                continue
            payload = {"item_id": item.id}
            if prepared := (item.query_json or {}).get("attachment_file"):
                payload["prepared_file"] = prepared
            await enqueue(s, "download_item", payload)
        return n


@on_retry("download_item")
async def _download_retried(job: Job) -> None:
    """Until its next attempt the item waits in the queue: the step it failed at is not under way any more."""
    item_id = int(job.payload_json["item_id"])
    async with session_scope() as s:
        item = await s.get(DownloadItem, item_id)
        if item is None or (item.query_json or {}).get("attachment_file") != job.payload_json.get("prepared_file"):
            return
        if not await interrupted(s, item):
            return
    await update_item(item_id, status="queued", progress=0)


@handler("download_item")
async def handle_download_item(job: Job) -> None:
    path = get_settings().staging_dir / job.payload_json["prepared_file"] if job.payload_json.get("prepared_file") else None
    await _handle_download_item(job, path)
    if path is not None:
        cleanup_dir(path.parent)


async def _handle_download_item(job: Job, prepared: Path | None) -> None:
    item_id = int(job.payload_json["item_id"])
    async with session_scope() as s:
        item = await s.get(DownloadItem, item_id)
        if item is None or item.status in ("done", "cancelled") or await filed(s, item):
            return
        qj = dict(item.query_json or {})
        if qj.get("attachment_file") != job.payload_json.get("prepared_file"):
            return  # a retry or a different attachment superseded this job
        chosen = item.chosen_candidate_json if qj.get("selected_file") or prepared is not None else None
        import_item_id = (qj.get("import") or {}).get("item")
        uncertain = False
        if import_item_id and not chosen and not qj.get("pick_only"):
            imported = await s.get(ImportItem, import_item_id)
            uncertain = (imported is not None and imported.match == "probable"
                         and not (imported.raw_json or {}).get("match_reviewed"))
        force = item.force
        user_id = item.user_id
        again = bool(item.log_json)
        batch = await s.get(DownloadBatch, item.batch_id)
        origin = ORIGINS.get(batch.origin if batch else "", "")
    if uncertain:
        await update_item(item_id, status="needs_review", error="Совпадение записи нужно подтвердить")
        return
    q = TrackQuery(**qj["query"])
    meta: dict[str, Any] = dict(qj.get("meta") or {})
    if not chosen and (ref := meta.get("track_ref") or (f"lib:{meta['track_id']}" if meta.get("track_id") else None)):
        async with session_scope() as s:
            q = await corrections.query(s, ref, q)
        if meta.get("title") == qj["query"]["title"]:
            meta["title"] = q.title
    pick_only = bool(qj.get("pick_only"))
    await step(item_id, "info", "Ещё одна попытка" if again else f"Запрос{origin}: {q.artist} — {q.title}{_mmss(q.duration_s)}")

    source_states: dict[str, SourceState] = {}
    await update_item(item_id, status="searching", progress=0, provider=None, search_sources_json={}, error=None)
    await upgrade.mark(meta, state="searching")

    # 1. catalog record (needed for tags; without it only a user-picked candidate may be downloaded). A picked
    # re-upload is looked up too: names from its title ("Трек – Исполнитель (без цензуры)") make poor tags.
    if not (meta.keys() - {"track_id"}) and not chosen and not pick_only:
        # nothing of the catalog yet (a file wanted for a known track, as after a restore: its `track_id` only)
        meta = {**(await resolve_catalog_meta(q) or {}), **{k: v for k, v in meta.items() if k == "track_id"}}
    elif chosen and not meta and not pick_only and (chosen.get("extra") or {}).get("reupload"):
        if t := await resolve_catalog_track(q):
            q, meta = query_from_track(t), meta_from_catalog(t)
            qj["query"] = q.model_dump()
    meta = await complete_meta(meta) if meta else meta
    if meta:
        q = q.model_copy(update={
            "duration_s": q.duration_s or meta.get("duration_s"),
            "isrc": q.isrc or meta.get("isrc"),
            "explicit": q.explicit if q.explicit is not None else meta.get("explicit"),
        })
        qj["meta"] = meta
        qj["query"] = q.model_dump()
        await update_item(item_id, query_json=qj)
    if not (meta.keys() - {"track_id"}) and not chosen and not pick_only:
        await step(item_id, "warn", "Записи в каталоге нет: без неё файл можно взять только по вашему выбору")

    # 2. already in the library?
    if not force and (not pick_only or chosen):
        async with session_scope() as s:
            target_id = meta.get("track_id")
            existing = await s.get(Track, target_id) if target_id else await find_owned(
                s, artist=q.artist, title=q.title, duration_s=q.duration_s, isrc=q.isrc,
                catalog_ref=meta.get("track_ref"),
            )
            have = await main_of(s, existing.id) if existing else None
            existing_id = existing.id if existing and have else None
            linked = bool(existing_id and existing is not None and existing.nd_song_id)
            other_file = bool(have and chosen and have.source_url != chosen.get("page_url"))
        if other_file:
            # the user picked another file of a song the library has (an uncensored re-upload of a censored copy):
            # it goes next to the old one as one more file of the same track, and is its main file from now on
            # (`library.files`: the ♥ in Navidrome moves to its song once it is scanned)
            force = True
            await step(item_id, "info", "Трек уже есть в библиотеке, но выбран другой файл: он ляжет рядом со старым")
        elif existing_id:
            await step(item_id, "ok", "Уже есть в библиотеке — скачивать не нужно")
            await _fold_into(existing_id, meta.get("track_ref"), user_id)
            item = await update_item(item_id, status="done" if linked else "importing", progress=1,
                                     track_id=existing_id, warnings=["Уже есть в библиотеке"])
            if linked and item is not None:
                async with session_scope() as s:
                    await imports_done(s, [item])
            await after_import(user_id, linked)
            return

    # 3. Russian tracks listed in Latin (Deezer translit): Cyrillic originals for the search, Russian source order
    pq = q
    if not chosen:
        q, pq = await russian_original(q, meta.get("upc"))
        if pq is not q:
            qj["query"], qj["provider_query"] = q.model_dump(), pq.model_dump()
            await update_item(item_id, query_json=qj)
            await step(item_id, "info", f"Название в латинице — ищу по русскому оригиналу: {pq.artist} — {pq.title}")

    # 4. providers in order: search → rank → try the best files; the next provider is asked only if needed.
    # An explicit Russian track takes only copies known to be uncensored first (from the sources, then re-uploads
    # by small channels); a possibly censored copy is the last resort.
    stage = staging_dir_for("dl", item_id)
    errors: list[str] = []
    all_cands: list[Candidate] = []
    last_reason = ""
    providers = svc.provider_order(pq, for_download=True)
    mcfg = get_settings().cfg.matching
    def automatic(candidates: list[Candidate]) -> list[Candidate]:
        return [c for c in candidates if same_recording(pq, c, duration_tolerance_s=mcfg.duration_tolerance_s)]

    guard = bool(meta) and not pick_only and not chosen and needs_uncensored(pq)
    verify_strict = bool(qj.get("verify_strict"))
    # Explicit Russian tracks never trust Yandex during the primary guarded pass; defer it to fallback (`held`).
    deferred = [p for p in providers if guard and p.name == "yandex"]
    primary = [p for p in providers if not (guard and p.name == "yandex")]
    held: list[Candidate] = []
    preview_task: asyncio.Task[verify.PreviewRef | None] | None = None
    if bool(meta) and not pick_only and not chosen and not upgrade.of_meta(meta) and acoustic.available():
        preview_task = asyncio.create_task(
            verify.fetch_preview_ref(
                ref=meta.get("track_ref"),
                deezer_track_id=meta.get("deezer_track_id"),
                preview_url=meta.get("preview_url"),
                isrc=q.isrc,
            )
        )
    preview_ready = False
    preview_val: verify.PreviewRef | None = None

    async def get_preview() -> verify.PreviewRef | None:
        nonlocal preview_ready, preview_val
        if preview_ready:
            return preview_val
        if preview_task is not None:
            preview_val = await preview_task
        preview_ready = True
        return preview_val

    # Multi-candidate acoustic consensus pool: used when strict verification has no preview reference
    # (grey-track autofill requires >= 2 agreeing providers when there is no catalog preview), or when
    # comparing multiple fallback `held` copies for censor-cut loudness gaps.
    want_consensus = False
    pool: list[tuple[Candidate, Path, probe.PostcheckResult, str | None]] = []
    pool_extras: PoolExtras = {}
    hedged: dict[str, asyncio.Task[tuple[list[Candidate], str | None]]] = {}
    state_lock = asyncio.Lock()
    try:
        if chosen:
            await step(item_id, "info", "Файл выбран вручную", Candidate(**chosen))
            ok, last_reason = await try_candidates(item_id, user_id, q, meta, [Candidate(**chosen)], stage, force,
                                                   prepared=prepared)
            if ok:
                return
        else:
            # the file the user has just listened to (GET /api/listen) goes first: they get what they heard
            heard = await listened_candidate(meta.get("track_ref"))
            if heard and meta and guard and not trusted_original(heard, mcfg):
                await step(item_id, "warn", "Файл, который вы слушали, отложен: возможно, это цензурная версия", heard)
            if heard and meta and not pick_only and automatic([heard]) and (not guard or trusted_original(heard, mcfg)):
                await step(item_id, "info", "Сначала файл, который вы слушали", heard)
                ok, last_reason = await try_candidates(
                    item_id, user_id, q, meta, [heard], stage, force, match_query=pq,
                    preview_getter=get_preview, verify_strict=verify_strict,
                )
                if ok:
                    return
            for idx, p in enumerate(primary):
                cands, err = await _search_with_hedge(primary, idx, pq, item_id, source_states, hedged, state_lock)
                if err:
                    errors.append(err)
                    await step(item_id, "bad", f"Источник не ответил — {err}", failed_provider=p.name)
                    continue
                await step(item_id, "info", f"Поиск в {p.name}: {files_word(len(cands))}")
                all_cands.extend(cands)
                await update_item(item_id, candidates_json=[c.model_dump(mode="json") for c in all_cands[:MAX_SHOWN]])
                if pick_only or not meta or not cands:
                    continue  # without a catalog record we only collect candidates for the user (PLAN 8.5.3)
                tries = automatic(cands)[:MAX_TRIES_PER_PROVIDER]
                if guard:
                    doubtful = [c for c in tries if not trusted_original(c, mcfg)]
                    held += doubtful
                    tries = [c for c in tries if trusted_original(c, mcfg)]
                    if doubtful:
                        await step(item_id, "warn", f"Отложено как возможно цензурное: {files_word(len(doubtful))} из {p.name}")
                    if not tries:
                        continue
                if verify_strict:
                    want_consensus = (await get_preview()) is None
                ok, reason = await try_candidates(
                    item_id, user_id, q, meta, tries, stage, force, match_query=pq,
                    preview_getter=get_preview, verify_strict=verify_strict,
                    collect_into=pool if want_consensus else None, collect_cap=3, extras_map=pool_extras,
                )
                if ok:
                    return
                last_reason = reason or last_reason
                if want_consensus and len(pool) >= 3:
                    break
            if guard and len(pool) < 3:
                if reups := await search_reuploads(pq, item_id, source_states, searched=primary):
                    shown = all_cands[:MAX_SHOWN - min(MAX_SHOWN_REUPLOADS, len(reups))] + reups[:MAX_SHOWN_REUPLOADS]
                    all_cands.extend(reups)
                    await update_item(item_id, candidates_json=[c.model_dump(mode="json") for c in shown])
                    await step(item_id, "info", f"Перезаливы без цензуры: {files_word(len(reups))}")
                    if verify_strict:
                        want_consensus = (await get_preview()) is None
                    ok, reason = await try_candidates(
                        item_id, user_id, q, meta, automatic(reups)[:MAX_TRIES_PER_PROVIDER],
                        stage, force, match_query=pq, preview_getter=get_preview, verify_strict=verify_strict,
                        collect_into=pool if want_consensus else None, collect_cap=3, extras_map=pool_extras,
                    )
                    if ok:
                        return
                    last_reason = reason or last_reason
                if deferred and len(pool) < 3:
                    for p, (cands, err) in zip(
                        deferred,
                        await search_download_sources(deferred, pq, item_id, source_states),
                        strict=True,
                    ):
                        if err:
                            errors.append(err)
                            await step(item_id, "bad", f"Источник не ответил — {err}", failed_provider=p.name)
                            continue
                        await step(item_id, "info", f"Поиск в {p.name}: {files_word(len(cands))}")
                        all_cands.extend(cands)
                        await update_item(item_id, candidates_json=[c.model_dump(mode="json") for c in all_cands[:MAX_SHOWN]])
                        held += automatic(cands)[:MAX_TRIES_PER_PROVIDER]
                if held and len(pool) < 3:
                    await step(item_id, "warn", "Ничего надёжного не нашлось — беру отложенные файлы")
                    if verify_strict:
                        want_consensus = (await get_preview()) is None
                    held_consensus = want_consensus or (len({c.provider for c in held}) >= 2 and acoustic.available())
                    ok, reason = await try_candidates(
                        item_id, user_id, q, meta, held, stage, force,
                        warning=MAYBE_CENSORED, match_query=pq, preview_getter=get_preview, verify_strict=verify_strict,
                        collect_into=pool if held_consensus else None, collect_cap=3, extras_map=pool_extras,
                    )
                    if ok:
                        return
                    last_reason = reason or last_reason
            if pool:
                picked, reason = await _pick_from_pool(
                    item_id, user_id, q, meta, pool, force,
                    preview=await get_preview(), guard=guard, verify_strict=verify_strict, extras_map=pool_extras,
                )
                if picked:
                    return
                last_reason = reason or last_reason
    finally:
        pending_tasks: list[asyncio.Task[object]] = list(hedged.values())
        if preview_task is not None:
            pending_tasks.append(preview_task)
        await _cancel_tasks(pending_tasks)
        stale_keys = [k for k, v in source_states.items() if v == "searching"]
        if stale_keys:
            for k in stale_keys:
                source_states.pop(k, None)
            await update_item(item_id, search_sources_json=dict(source_states))
        cleanup_dir(stage)

    if verify_strict:
        await update_item(item_id, status="cancelled", error=None)
        await step(item_id, "info", "Подтверждённой записи не нашлось — трек остаётся без файла"
                   + (f" ({last_reason})" if last_reason else ""))
        return
    if upgrade.of_meta(meta):  # nothing better than the file there is: it stays, and nobody is asked anything
        await upgrade.mark(meta, state="none", note=last_reason or "в источниках ничего не нашлось")
        await update_item(item_id, status="cancelled", error=None)
        await step(item_id, "info", "Лучше файла не нашлось — остаётся тот, что есть" + (f" ({last_reason})" if last_reason else ""))
        return
    if chosen:
        verdict, kind = f"Файл не подошёл ({last_reason})", "rejected"
    elif not all_cands:
        if errors and len(errors) >= len(providers):
            raise RuntimeError("все источники недоступны: " + "; ".join(errors))
        verdict, kind = "Не найдено ни в одном источнике", "not_found"
    elif pick_only:
        await update_item(item_id, status="needs_review", error=None)
        await step(item_id, "info", "Поиск завершён — выберите файл")
        return
    elif not meta:
        sure = classify(all_cands, get_settings().cfg.matching) == "auto"
        verdict, kind = "Нет записи в каталоге — " + ("подтвердите файл" if sure else "выберите файл"), "no_catalog_record"
    else:
        verdict, kind = "Ни один кандидат не подошёл" + (f" ({last_reason})" if last_reason else ""), "none_fit"
    await update_item(item_id, status="needs_review", error=verdict, error_kind=kind)
    await step(item_id, "bad", f"Итог: {verdict[0].lower()}{verdict[1:]}. Нужен ваш выбор")


async def _fold_into(track_id: int, ref: str | None, user_id: int) -> None:
    """The song asked for by `ref` is the library's track `track_id`: the record is the track's from now on, and a
    track without a file made of it before (a like, a transfer's row — «Любимое» showed it apart, without its file,
    named as the catalog spells it) becomes the track (`tracks.fold`)."""

    if not ref:
        return
    async with session_scope() as s:
        into = await s.get(Track, track_id)
        stub = await registry.by_ref(s, ref)
        if into is None:
            return
        changed = await registry.fold(s, stub, into) if stub is not None and stub.id != into.id else set()
        if stub is None or stub.id != into.id:
            await registry.bind_refs(s, into, [ref])
        for p in (await s.execute(select(Playlist).where(Playlist.id.in_(changed)))).scalars() if changed else []:
            if p.kind == "user":
                await enqueue_mirror(s, p.id)
        await s.commit()
    if changed:
        notify()
        bus.publish(user_id, "library", {"kind": "changed", "album_id": None})


async def _cancel_tasks(tasks: Sequence[asyncio.Task[object]]) -> None:
    pending = [t for t in tasks if not t.done()]
    for t in pending:
        t.cancel()
    if pending:
        with suppress(asyncio.CancelledError):
            await asyncio.gather(*pending, return_exceptions=True)


async def _search_one_source(
    provider: Provider,
    q: TrackQuery,
    item_id: int,
    states: dict[str, SourceState],
    lock: asyncio.Lock,
    *,
    mark_searching: bool = True,
) -> tuple[list[Candidate], str | None]:
    if mark_searching:
        async with lock:
            states[provider.name] = "searching"
            await update_item(item_id, status="searching", provider=None, progress=0, search_sources_json=dict(states))
    try:
        candidates, error = await search_provider(provider, q, item_id)
    except asyncio.CancelledError:
        if states.get(provider.name) == "searching":
            states.pop(provider.name, None)
        raise
    async with lock:
        states[provider.name] = "error" if error else "ready" if candidates else "empty"
        await update_item(item_id, search_sources_json=dict(states))
    return candidates, error


async def _search_with_hedge(
    providers: list[Provider],
    idx: int,
    q: TrackQuery,
    item_id: int,
    states: dict[str, SourceState],
    hedged: dict[str, asyncio.Task[tuple[list[Candidate], str | None]]],
    lock: asyncio.Lock,
) -> tuple[list[Candidate], str | None]:
    provider = providers[idx]
    if existing := hedged.pop(provider.name, None):
        return await existing
    curr = asyncio.create_task(_search_one_source(provider, q, item_id, states, lock))
    try:
        next_p = providers[idx + 1] if idx + 1 < len(providers) else None
        if (
            next_p is not None
            and provider.name in FAST_PROVIDERS
            and next_p.name in FAST_PROVIDERS
            and next_p.name not in hedged
        ):
            done, _ = await asyncio.wait({curr}, timeout=HEDGE_DELAY_S)
            if not done:
                hedged[next_p.name] = asyncio.create_task(_search_one_source(next_p, q, item_id, states, lock))
        return await curr
    finally:
        if not curr.done():
            curr.cancel()
            with suppress(asyncio.CancelledError):
                await curr


async def search_download_sources(providers: list[Provider], q: TrackQuery, item_id: int,
                                  states: dict[str, SourceState]) -> list[tuple[list[Candidate], str | None]]:
    if not providers:
        return []
    for provider in providers:
        states[provider.name] = "searching"
    await update_item(item_id, status="searching", provider=None, progress=0, search_sources_json=dict(states))
    lock = asyncio.Lock()
    return await asyncio.gather(
        *(_search_one_source(provider, q, item_id, states, lock, mark_searching=False) for provider in providers)
    )


async def search_reuploads(q: TrackQuery, item_id: int, states: dict[str, SourceState], *,
                           searched: list[Provider] | None = None) -> list[Candidate]:
    """Re-uploads by small channels known to be uncensored (titled so, or uploaded before the law), best first.
    Sources in `searched` (the regular order already had them) are not asked again."""
    cfg = get_settings().cfg.matching
    providers = [p for p in svc.reupload_providers() if p not in (searched or [])]
    found = await search_download_sources(providers, q, item_id, states)
    for _, err in found:
        if err:
            log.info("re-uploads: %s", err, extra={"item_id": item_id})
    return rank_candidates(q, [c for cands, _ in found for c in cands if trusted_original(c, cfg)], cfg)


async def _pick_from_pool(
    item_id: int,
    user_id: int,
    q: TrackQuery,
    meta: dict[str, object],
    pool: list[tuple[Candidate, Path, probe.PostcheckResult, str | None]],
    force: bool,
    *,
    preview: verify.PreviewRef | None,
    guard: bool,
    verify_strict: bool,
    extras_map: PoolExtras | None = None,
) -> tuple[bool, str]:
    """Choose the winning recording from a multi-source candidate pool via acoustic consensus & censor-gap checks."""
    mcfg = get_settings().cfg.matching
    samples = [
        verify.CandidateSample(
            key=str(idx),
            path=path,
            bitrate_kbps=check.info.bitrate_kbps if check.info else cand.bitrate_kbps,
            codec=check.info.codec if check.info else None,
            duration_s=check.info.duration_s if check.info else cand.duration_s,
            meta_score=cand.score,
            trusted_uncensored=trusted_original(cand, mcfg),
            blown_from_kbps=check.blown_from_kbps,
        )
        for idx, (cand, path, check, _warn) in enumerate(pool)
    ]
    results = await verify.analyze_candidates(samples, preview=preview, guard_uncensored=guard)
    winner = next((r for r in results if r.recommended), None)
    if winner is None:
        return False, "Ни одна из скачанных записей не совпала с эталоном каталога"
    if verify_strict and winner.matches_preview is not True and winner.cluster_size < 2:
        return False, "Недостаточно совпадений между источниками для автоматического принятия"

    win_idx = int(winner.key)
    cand, path, check, warning = pool[win_idx]
    # If two copies of one recording differed by muted censor cuts and our winner had none, drop MAYBE_CENSORED.
    if warning == MAYBE_CENSORED and winner.censored_gaps == 0 and any(
        r.cluster == winner.cluster and r.censored_gaps > 0 for r in results
    ):
        warning = None
    note = f"; {winner.note}" if winner.note else ""
    await step(item_id, "ok", f"Выбран после сравнения {len(pool)} записей{note}", cand)
    chroma, loud = (extras_map or {}).get(path, (None, None))
    await import_downloaded(
        item_id, user_id, q, meta, cand, path, check, force, warning=warning, chroma=chroma, loudness_info=loud
    )
    return True, ""


async def _fetch_candidate_file(
    item_id: int,
    q: TrackQuery,
    meta: dict[str, Any],
    cand: Candidate,
    stage: Path,
    force: bool,
    *,
    prepared: Path | None,
    upgrade_of: int | None,
) -> tuple[Path | None, probe.PostcheckResult | None, probe.LoudnessInfo | None, str]:
    """Acquire one candidate file (prepared upload, reusable playback copy, or provider fetch) and postcheck it."""
    pcfg = get_settings().cfg
    provider = svc.providers.get(cand.provider)
    last_pub = [0.0]
    loop = asyncio.get_running_loop()

    def on_progress(frac: float, _last=last_pub, _loop=loop) -> None:
        # may be called from a worker thread (yt-dlp)
        if frac - _last[0] >= 0.05 or frac >= 1:
            _last[0] = frac
            _loop.call_soon_threadsafe(
                lambda f=round(frac, 3): _loop.create_task(update_item(item_id, progress=f))
            )

    check: probe.PostcheckResult | None = None
    loud: probe.LoudnessInfo | None = None
    try:
        if prepared is not None:
            path = stage / prepared.name
            await asyncio.to_thread(shutil.copyfile, prepared, path)
        else:
            path = None
            if not force and not upgrade_of:
                try:
                    path = await copies.stage_playback_file(cand, stage, meta.get("track_ref"))
                except state.ListenError as e:
                    log.debug("downloads: playback copy unusable for item %s: %s", item_id, e)
            if path is not None:
                await update_item(item_id, status="tagging", progress=1)
                check, loud = await probe.postcheck_and_loudness(
                    path, expected_s=q.duration_s or cand.duration_s,
                    tolerance_s=pcfg.matching.duration_tolerance_s,
                    silence_warn_s=pcfg.postcheck.silence_warn_s,
                )
                if check.ok:
                    await step(item_id, "info", "Использована временная копия плеера", cand)
                else:
                    await step(item_id, "warn", f"Временная копия плеера не подошла: {check.reason}", cand)
                    path.unlink(missing_ok=True)
                    path, check, loud = None, None, None
                    await update_item(item_id, status="downloading", progress=0)
            if path is None:
                if provider is None:
                    return None, None, None, ""
                path = await provider.fetch(cand, stage, on_progress=on_progress)
    except (*EXTERNAL_ERRORS, ValueError, RuntimeError) as e:
        log.warning("fetch failed %s: %r", cand.page_url, e, extra={"item_id": item_id})
        await step(item_id, "bad", f"Не скачался: {e}"[:300], cand)
        return None, None, None, f"{cand.provider}: {e}"
    if check is None:
        await update_item(item_id, status="tagging", progress=1)
        check, loud = await probe.postcheck_and_loudness(
            path, expected_s=q.duration_s or cand.duration_s,
            tolerance_s=pcfg.matching.duration_tolerance_s,
            silence_warn_s=pcfg.postcheck.silence_warn_s,
        )
    if not check.ok:
        path.unlink(missing_ok=True)
        await step(item_id, "bad", f"Не подошёл: {check.reason}", cand)
        return None, None, None, f"{cand.provider}: {check.reason}"
    return path, check, loud, ""


async def try_candidates(item_id: int, user_id: int, q: TrackQuery, meta: dict[str, Any], cands: list[Candidate],
                         stage: Path, force: bool, *, warning: str | None = None,
                         prepared: Path | None = None, match_query: TrackQuery | None = None,
                         preview: verify.PreviewRef | None = None, preview_getter: PreviewGetter | None = None,
                         verify_strict: bool = False,
                         collect_into: list[tuple[Candidate, Path, probe.PostcheckResult, str | None]] | None = None,
                         collect_cap: int = 3, extras_map: PoolExtras | None = None) -> tuple[bool, str]:
    """Download candidates one by one until one passes the post-download check and is imported. `warning` goes
    to the imported track's warnings. When `collect_into` is given, verified files are collected into the pool
    for cross-source acoustic consensus and censor-gap comparison instead of importing the first file immediately."""
    pcfg = get_settings().cfg
    last_reason = ""
    # a file that says more than it sounds like (made of a poorer one) waits: another may be the real thing
    spare: tuple[Candidate, Path, probe.PostcheckResult, bytes | None, probe.LoudnessInfo | None] | None = None
    upgrade_of = upgrade.of_meta(meta)
    collected_here = 0
    for cand in cands:
        await update_item(item_id, status="tagging" if prepared else "downloading", provider=cand.provider,
                          chosen_candidate_json=cand.model_dump(mode="json"), progress=1 if prepared else 0)
        path, check, loud, err_reason = await _fetch_candidate_file(
            item_id, q, meta, cand, stage, force, prepared=prepared, upgrade_of=upgrade_of
        )
        if path is None or check is None:
            last_reason = err_reason or last_reason
            continue
        if match_query is not None and check.info and check.info.tags:
            tags = check.info.tags
            embedded = cand.model_copy(update={
                "title": tags.get("title") or cand.title,
                "artist": tags.get("artist") or cand.artist,
                "extra": {"isrc": tags.get("isrc") or tags.get("tsrc") or cand.extra.get("isrc"),
                          "version": cand.extra.get("version") if not tags.get("title") else None},
            })
            if not same_recording(match_query, embedded, duration_tolerance_s=pcfg.matching.duration_tolerance_s):
                last_reason = "Теги скачанного файла не совпадают с записью"
                path.unlink(missing_ok=True)
                await step(item_id, "warn", last_reason, cand)
                continue
        psim: float | None = None
        chroma: bytes | None = None
        resolved_preview = preview
        if resolved_preview is None and preview_getter is not None and not upgrade_of:
            resolved_preview = await preview_getter()
        if resolved_preview is not None and not upgrade_of:
            psim, chroma = await verify.preview_likeness_with_chroma(path, resolved_preview)
            if psim is not None and psim < verify.PREVIEW_WRONG:
                last_reason = f"Запись не совпадает с превью каталога ({round(psim * 100)}%)"
                path.unlink(missing_ok=True)
                await step(item_id, "warn", last_reason, cand)
                continue
            if verify_strict and psim is not None and psim < verify.PREVIEW_MATCH and collect_into is None:
                last_reason = f"Недостаточное сходство с каталогом ({round(psim * 100)}%)"
                path.unlink(missing_ok=True)
                await step(item_id, "warn", last_reason, cand)
                continue
        if check.blown_from_kbps and upgrade_of and not meta.get("identify"):  # made of a poorer file: no better than what there is
            last_reason = f"{cand.provider}: по звуку около {check.blown_from_kbps} кбит/с"
            path.unlink(missing_ok=True)
            await step(item_id, "bad", f"Не подошёл на замену: по звуку около {check.blown_from_kbps} кбит/с", cand)
            continue
        # (a file fetched to tell what a track is — `identify` — is weighed as any other, below: it is there to be
        # compared by the sound, and is counted for what it sounds like, not for what it says. It is never put aside
        # to be brought in as a download of its own: that made a second track of the song)
        if check.blown_from_kbps and not upgrade_of and collect_into is None:
            said = check.info.bitrate_kbps if check.info else cand.bitrate_kbps
            await step(item_id, "warn", f"Отложен: заявлено {said} кбит/с, а по звуку около {check.blown_from_kbps}", cand)
            if spare is None:
                spare = (cand, path, check, chroma, loud)
            else:
                path.unlink(missing_ok=True)
            continue
        if upgrade_of:  # a better file in the place of a weak one: weighed against the track's own (library/upgrade.py)
            done, words = await upgrade.take(meta, path, check, cand, user_id)
            if done is None:
                last_reason = f"{cand.provider}: {words}"
                path.unlink(missing_ok=True)
                await step(item_id, "bad", f"Не подошёл на замену: {words}", cand)
                continue
            await update_item(item_id, status="done", progress=1, track_id=upgrade_of, error=None)
            await step(item_id, "ok", ("Файл заменён: " if done == "replaced" else "Файл отложен, решение за слушателем: ") + words, cand)
            bus.publish(user_id, "library", {"kind": "imported", "track_id": upgrade_of})
            if done == "replaced":
                await after_import(user_id, linked=False)
            return True, ""
        if collect_into is not None:
            # Keep a unique staging copy per pooled candidate so later fetches don't overwrite the same filename.
            pooled = stage / f"pool_{len(collect_into)}_{path.name}"
            if pooled != path:
                await asyncio.to_thread(path.rename, pooled)
                path = pooled
            collect_into.append((cand, path, check, warning))
            if extras_map is not None:
                extras_map[path] = (chroma, loud)
            collected_here += 1
            extra = f", каталог {round(psim * 100)}%" if psim is not None else ""
            await step(item_id, "info", f"Добавлен в сравнение (#{len(collect_into)}{extra})", cand)
            # At most 1 candidate per provider pass so we compare across different providers when possible.
            if len(collect_into) >= collect_cap or collected_here >= 1:
                return False, last_reason
            continue
        if spare is not None:
            spare[1].unlink(missing_ok=True)
        bitrate = f", {cand.bitrate_kbps} кбит/с" if cand.bitrate_kbps else ""
        ref_note = f", каталог {round(psim * 100)}%" if psim is not None else ""
        await step(item_id, "ok", f"Выбран: совпадение {cand.score:.2f}{bitrate}{ref_note}; проверка после скачивания пройдена", cand)
        await import_downloaded(
            item_id, user_id, q, meta, cand, path, check, force, warning=warning, chroma=chroma, loudness_info=loud
        )
        return True, ""
    if spare is not None and not upgrade_of:
        cand, path, check, spare_chroma, spare_loud = spare
        said = check.info.bitrate_kbps if check.info else cand.bitrate_kbps
        check.warnings = [*check.warnings, f"Заявлено {said} кбит/с, по звуку около {check.blown_from_kbps}: файл сделан из худшего"]
        await step(item_id, "warn", "Выбран: лучше не нашлось — беру отложенный, с пометкой о качестве", cand)
        await import_downloaded(
            item_id, user_id, q, meta, cand, path, check, force,
            warning=warning, chroma=spare_chroma, loudness_info=spare_loud,
        )
        return True, ""
    return False, last_reason


async def import_downloaded(item_id: int, user_id: int, q: TrackQuery, meta: dict[str, Any], cand: Candidate,
                            path: Path, check: probe.PostcheckResult, force: bool, *, warning: str | None = None,
                            chroma: bytes | None = None,
                            loudness_info: probe.LoudnessInfo | None = None) -> None:
    await update_item(item_id, status="tagging", progress=1)
    cover = await fetch_cover(meta.get("cover_url") or cand.cover_url)
    release_date = parse_date(meta.get("release_date"))
    single = meta.get("record_type") == "single"
    spec = ImportSpec(
        artist=q.artist,
        title=q.title,
        artists=meta.get("artists") or [],
        artist_refs=meta.get("artist_refs") or [],
        album=meta.get("album"),
        album_artist=meta.get("album_artist") or q.artist,
        catalog_album_ref=meta.get("album_ref"),
        year=meta.get("year") or (release_date.year if release_date else cand.year),
        release_date=release_date,
        release_type={"compile": "compilation"}.get(meta.get("record_type", ""), meta.get("record_type"))
        or ("album" if meta.get("album") else None),
        track_no=meta.get("track_no") or (1 if single else None),
        track_total=meta.get("track_total"),
        disc_no=meta.get("disc_no") or 1,
        genre=meta.get("genre"),
        genre_source=meta.get("genre_source"),
        isrc=meta.get("isrc") or q.isrc,
        explicit=meta.get("explicit") if meta.get("explicit") is not None else cand.explicit,
        deezer_track_id=meta.get("deezer_track_id"),
        ref=meta.get("track_ref") if not str(meta.get("track_ref") or "").startswith(("nd:", "file:")) else None,
        track_id=meta.get("track_id"),  # a file chosen for a track known by its name alone: it is that track's
        deezer_album_id=meta.get("deezer_album_id"),
        upc=meta.get("upc"),
        cover=cover,
        source=cand.provider,
        source_url=cand.page_url,
        source_upload_date=cand.upload_date,
        duration_s=round(check.info.duration_s) if check.info and check.info.duration_s else q.duration_s,
        bitrate_kbps=check.info.bitrate_kbps if check.info else cand.bitrate_kbps,
        codec=check.info.codec if check.info else None,
        warnings=list(check.warnings or []) + ([warning] if warning else []),
        added_by=user_id,
        force=force,
        chroma=chroma,
        loudness_info=loudness_info,
        why="download",
        download_item_id=item_id,
    )
    await update_item(item_id, status="importing")
    async with session_scope() as s:
        track = await import_file(s, path, spec)
        track_id = track.id
        url = meta.get("cover_url") or cand.cover_url
        if cover is None and url and track.album_id:
            album = await s.get(Album, track.album_id)
            if album is not None and not album.cover_path:
                # the catalog did not give the picture just now: the album gets it when it does (`handle_album_cover`)
                await owe_cover(s, album.id, url)
                await s.commit()
    await update_item(item_id, track_id=track_id, warnings=spec.warnings, error=None)
    await step(item_id, "ok", "Теги и обложка записаны, файл в библиотеке"
               + (f". Замечания: {'; '.join(str(w) for w in spec.warnings)}" if spec.warnings else ""))
    bus.publish(user_id, "library", {"kind": "imported", "track_id": track_id})
    if meta.get("track_ref"):
        await forget(meta["track_ref"])  # from now on listening plays the library file
    await after_import(user_id, linked=False)


async def after_import(user_id: int, linked: bool) -> None:
    if not linked:
        async with session_scope() as s:
            await enqueue_scan(s)
    notify()


@on_final_failure("download_item")
async def _download_failed(job: Job, exc: Exception) -> None:
    if prepared := job.payload_json.get("prepared_file"):
        cleanup_dir((get_settings().staging_dir / prepared).parent)
    async with session_scope() as s:
        item = await s.get(DownloadItem, int(job.payload_json["item_id"]))
        if item is None or item.status == "cancelled" or (item.query_json or {}).get("attachment_file") != job.payload_json.get("prepared_file"):
            return
        meta = dict(((item.query_json if item else None) or {}).get("meta") or {})
    await upgrade.mark(meta, state="none", note=f"поиск не удался: {exc}"[:300])
    await update_item(int(job.payload_json["item_id"]), status="failed", error=f"{exc}"[:500])
    await step(int(job.payload_json["item_id"]), "bad", f"Итог: загрузка не удалась — {exc}"[:500])
