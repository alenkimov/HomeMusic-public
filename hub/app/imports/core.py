"""An import's life: sign-in → fetch (a snapshot of the collection) → preview → matching in batches → apply.

Job kinds (below the user's work in the queue, `PRIORITY_IMPORT` — but for the sign-in and the reading of the
collection, which the user waits for on the screen: `PRIORITY_ASKED`):
- `import_auth`      — waits for the user to confirm the sign-in code, then fetches (Yandex); for VK, whose code the
                       user types here (`answer_auth`), only ends a sign-in nobody finished (`import_create`)
- `import_fetch`     — reads the collection from the service into collections and items, checks the library
                       (`import_fetch`)
- `import_resolve`   — matches a batch of rows (`resolve.py`) and acts on them (`apply.py`), queues the next batch
- `import_playlists` — settles the Hub's playlists (coalesced: one per import)
- `import_likes`     — mirrors the transfer's likes to Navidrome on the general queue
- `import_finish`    — when the downloads are over: the last rewrite, ★ albums and artists, the token goes

Modes: `economy` — playlists and ♥ at once from what the library has, the rest is listened to from the sources
(the Import page, `playQueue` in the app) and downloaded once listened to (`listened`); `full` — everything is
downloaded in the background.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app import integrations
from app.catalog.lookup import CatalogUnavailable
from app.db import session_scope
from app.imports import apply
from app.imports.import_state import (
    FINISH_RECHECK_S,
    KIND_ORDER,
    PLAYLIST_UPDATE_LOCK,
    PLAYLISTS_DELAY_S,
    PRIORITY_LIKES,
    RESOLVE_BATCH,
    RESOLVE_CONCURRENCY,
    TRACK_KINDS,
    _running_transfer,
    enqueue_once,
    publish,
)
from app.imports.resolve import Resolution, resolve_album, resolve_artist, resolve_track
from app.jobs.queue import PRIORITY_IMPORT, PermanentError, RetryLater, enqueue, handler, notify
from app.models.base import utcnow
from app.models.downloads import DownloadItem
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.library import TrackFile
from app.models.system import Job
from app.tidy.recheck import request as check_recordings

log = logging.getLogger(__name__)


async def start(s: AsyncSession, imp: Import, *, collection_ids: list[int], mode: str, download_albums: bool,
                keep_token: bool, copy_likes: bool, extra: dict[str, Any] | None = None) -> None:
    if imp.status != "preview":
        raise PermanentError("Импорт уже запущен")
    selected = set(collection_ids)
    for c in (await s.execute(select(ImportCollection).where(ImportCollection.import_id == imp.id))).scalars():
        c.selected = c.id in selected
        if c.selected and c.kind == "likes" and not copy_likes:
            c.kind = "playlist"
    imp.mode = mode
    imp.keep_token = keep_token or imp.method == "saved"
    if imp.keep_token:
        await integrations.retain_import(s, imp)
    imp.options_json = {**(imp.options_json or {}), "download_albums": download_albums, "copy_likes": copy_likes,
                        "extra": extra or {}}  # «После переноса»: `apply.apply_extras`
    imp.status = "running"
    imp.started_at = utcnow()
    await enqueue(s, "import_resolve", {"import_id": imp.id}, priority=PRIORITY_IMPORT)


async def _next_batch(s: AsyncSession, imp: Import) -> list[tuple[ImportItem, ImportCollection]]:
    rows = (await s.execute(
        select(ImportItem, ImportCollection)
        .join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
        .where(ImportItem.import_id == imp.id, ImportItem.status == "pending", ImportCollection.selected.is_(True))
    )).all()
    # likes from the oldest: each downloaded one then lands on top of «Любимое» (`apply.sync_likes`)
    rows = sorted(rows, key=lambda r: (KIND_ORDER.get(r[1].kind, 9), r[1].position,
                                       -r[0].position if r[1].kind == "likes" else r[0].position))
    return [(it, c) for it, c in rows[:RESOLVE_BATCH]]


@handler("import_resolve")
async def handle_resolve(job: Job) -> None:
    import_id = int(job.payload_json["import_id"])
    async with session_scope() as s:
        imp = await _running_transfer(s, import_id)
        if imp is None:
            return
        batch = await _next_batch(s, imp)
        ids = [(it.id, c.kind) for it, c in batch]
    sem = asyncio.Semaphore(RESOLVE_CONCURRENCY)
    down = False

    async def one(item_id: int, kind: str) -> tuple[bool, Resolution | None]:
        nonlocal down
        async with sem:
            async with session_scope() as s:
                it = await s.get(ImportItem, item_id)
                if it is None or it.status != "pending":
                    return False, None
                raw, external_id = it.raw_json or {}, it.external_id
            try:
                if kind == "albums":
                    r = await resolve_album(imp.source, external_id, raw)
                elif kind == "artists":
                    r = await resolve_artist(imp.source, external_id, raw)
                else:
                    r = await resolve_track(imp.source, external_id, raw)
            except CatalogUnavailable as e:
                log.warning("import %s: catalog down: %s", import_id, e)
                down = True
                return False, None
            return True, r

    resolved = await asyncio.gather(*(one(i, k) for i, k in ids))

    async with session_scope() as s:
        imp = await _running_transfer(s, import_id, lock=True)
        if imp is None:
            return
        track_ids: set[int] = set()
        for (item_id, kind), (ready, resolution) in zip(ids, resolved, strict=True):
            if ready and (item := await s.get(ImportItem, item_id)) is not None and item.status == "pending":
                await apply.decide(s, imp, item, kind, resolution)
                if item.track_id and kind in ("playlist", "likes"):
                    track_ids.add(item.track_id)
        await check_recordings(s, track_ids)
        await enqueue_once(s, "import_playlists", import_id, delay_s=0 if not down else PLAYLISTS_DELAY_S)
        if down:
            await enqueue(s, "import_resolve", {"import_id": import_id}, delay_s=60, priority=PRIORITY_IMPORT)
        elif await _next_batch(s, imp):
            await enqueue(s, "import_resolve", {"import_id": import_id}, priority=PRIORITY_IMPORT)
        else:
            await enqueue_once(s, "import_finish", import_id)
    notify()
    publish(imp)


@handler("import_playlists")
async def handle_playlists(job: Job) -> None:
    import_id = int(job.payload_json["import_id"])
    async with session_scope() as s:
        await s.execute(select(func.pg_advisory_xact_lock(PLAYLIST_UPDATE_LOCK, import_id)))
        imp = await s.get(Import, import_id)
        if imp is None or imp.status in ("failed", "preview"):  # a stopped import keeps what it has done in order
            return
        await apply.refresh_items(s, imp)
        await apply.sync_playlists(s, imp)
        await apply.apply_extras(s, imp)
        if await s.scalar(select(ImportCollection.id).where(
                ImportCollection.import_id == imp.id, ImportCollection.kind == "likes",
                ImportCollection.selected.is_(True)).limit(1)) is not None:
            # the general queue goes by priority, then by time: at the transfer's own priority the ♥ would wait
            # for every download queued before it
            await enqueue_once(s, "import_likes", import_id, priority=PRIORITY_LIKES)
    notify()
    publish(imp)


@handler("import_likes")
async def handle_likes(job: Job) -> None:
    async with session_scope() as s:
        imp = await s.get(Import, int(job.payload_json["import_id"]))
        if imp is None or imp.status in ("failed", "preview"):
            return
        await apply.sync_likes(s, imp)
    publish(imp)


@handler("import_finish")
async def handle_finish(job: Job) -> None:
    import_id = int(job.payload_json["import_id"])
    async with session_scope() as s:
        await s.execute(select(func.pg_advisory_xact_lock(PLAYLIST_UPDATE_LOCK, import_id)))
        imp = await _running_transfer(s, import_id)
        if imp is None:
            return
        await apply.refresh_items(s, imp)
        active = await apply.active_downloads(s, imp)
        if not active:
            await apply.sync_playlists(s, imp)
            await apply.apply_extras(s, imp)
    if active:
        raise RetryLater(FINISH_RECHECK_S, f"{active} downloads under way")
    async with session_scope() as s:
        imp = await _running_transfer(s, import_id)
        if imp is None:
            return
        await apply.sync_likes(s, imp)
        # sync_likes takes its own lock before updating the import, so check the transfer state after it returns.
        status = await s.scalar(select(Import.status).where(Import.id == import_id).with_for_update(key_share=True))
        if status == "running":
            await apply.star_albums_artists(s, imp)
            imp.status = "done"
            imp.finished_at = utcnow()
            if not imp.keep_token:
                await integrations.release_import(s, imp)
    if status == "paused":
        raise RetryLater(0, "transfer paused")
    if status != "running":
        return
    log.info("import %s done", import_id)
    publish(imp)


async def download_all(s: AsyncSession, imp: Import) -> int:
    """Economy → full: what waits for a listen is downloaded now."""
    imp.mode = "full"
    rows = (await s.execute(
        select(ImportItem, ImportCollection).join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
        .where(ImportItem.import_id == imp.id, ImportItem.status == "waiting"))).all()
    n = 0
    for it, coll in rows:
        if coll.kind == "albums":
            if (imp.options_json or {}).get("download_albums"):
                n += await apply.queue_album(s, imp, it)
            continue
        if await apply.queue_track(s, imp, it, coll.kind):
            n += 1
    if imp.status == "done" and n:
        imp.status, imp.finished_at = "running", None
        await enqueue_once(s, "import_finish", imp.id)
    return n


async def listened(user_id: int, ref: str) -> None:
    """A track of an economy import was listened to: download it (the user's own work, not background)."""
    async with session_scope() as s:
        rows = (await s.execute(
            select(ImportItem, ImportCollection, Import)
            .join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
            .join(Import, Import.id == ImportItem.import_id)
            .where(Import.user_id == user_id, ImportItem.ref == ref, ImportItem.status == "waiting")
        )).all()
        for it, coll, imp in rows:
            await apply.queue_track(s, imp, it, coll.kind, priority=0)
    if rows:
        notify()


async def downloads_done(s: AsyncSession, items: list[DownloadItem]) -> None:
    """Downloads of imports have finished: their playlists are rewritten soon (one rewrite for many)."""
    ids = {int(imp["id"]) for i in items if (imp := (i.query_json or {}).get("import"))}
    for import_id in ids:
        await enqueue_once(s, "import_playlists", import_id, delay_s=PLAYLISTS_DELAY_S)


async def reconcile_filed(s: AsyncSession, *, track_id: int | None = None,
                          download_id: int | None = None) -> list[DownloadItem]:
    """A transfer can get the file for its track outside its own download."""
    unresolved = ("waiting", "queued", "failed", "not_found")
    filed = [
        ImportCollection.id == ImportItem.collection_id, ImportCollection.selected,
        ImportCollection.kind.in_(TRACK_KINDS), TrackFile.track_id == ImportItem.track_id, TrackFile.main,
    ]
    if track_id is not None:
        filed.append(ImportItem.track_id == track_id)
    if download_id is not None:
        filed.append(ImportItem.download_item_id == download_id)

    other = aliased(ImportItem)
    shared_with_other_track = select(other.id).where(
        other.download_item_id == DownloadItem.id, other.status != "skipped", other.track_id != ImportItem.track_id,
    ).correlate(DownloadItem, ImportItem).exists()
    log_entry = {"t": utcnow().isoformat(), "kind": "ok", "text": "Файл уже добавлен к треку в библиотеке"}
    downloads = list(await s.scalars(
        update(DownloadItem).where(
            *filed, ImportItem.status.in_((*unresolved, "done")),
            DownloadItem.id == ImportItem.download_item_id, DownloadItem.import_id == ImportItem.import_id,
            # one still waiting for its turn too: it is not to be shown as going to be looked for (its job finds it done)
            DownloadItem.status.in_(("failed", "needs_review", "queued")), ~DownloadItem.force, ~DownloadItem.hidden,
            ~shared_with_other_track,
            (DownloadItem.track_id.is_(None) | (DownloadItem.track_id == ImportItem.track_id)),
        ).values(
            status="done", progress=1, error=None, track_id=ImportItem.track_id, provider=TrackFile.source,
            warnings=TrackFile.warnings, chosen_candidate_json=None,
            log_json=DownloadItem.log_json.concat(literal([log_entry], JSONB)),
        ).returning(DownloadItem).execution_options(populate_existing=True)
    ))
    ids = set(await s.scalars(update(ImportItem).where(
        *filed, ImportItem.status.in_(unresolved),
        ~select(DownloadItem.id).where(
            DownloadItem.id == ImportItem.download_item_id, DownloadItem.status == "done",
            DownloadItem.track_id != ImportItem.track_id,
        ).correlate(ImportItem).exists(),
    ).values(status="done").returning(ImportItem.import_id)))
    ids.update(item.import_id for item in downloads if item.import_id is not None)
    for import_id in sorted(ids):
        await enqueue_once(s, "import_playlists", import_id)
    return downloads
