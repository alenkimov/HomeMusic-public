"""Fetching an import: a snapshot of the service's collections, stored as collections and items
(job `import_fetch`)."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import integrations
from app.db import session_scope
from app.imports.import_state import publish, set_status
from app.imports.resolve import owned_track
from app.imports.sources import spotify, vk, yandex
from app.imports.sources.base import Snapshot, SourceError
from app.jobs.queue import PRIORITY_IMPORT, enqueue, handler, notify, on_final_failure
from app.models.base import utcnow
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.system import Job

log = logging.getLogger(__name__)


async def fetch_snapshot(imp: Import) -> Snapshot:
    token = None
    if imp.connection_id is not None:
        async with session_scope() as s:
            connection = await integrations.import_connection(s, imp)
            if connection:
                token = await integrations.credential(s, connection.id)
    if imp.source == "vk":
        if not token:
            raise SourceError("Вход в ВК не сохранён — войдите заново")
        return await vk.fetch(token)
    if imp.source == "spotify" and imp.method == "saved":
        if not token:
            raise SourceError("Вход в Spotify не сохранён — войдите заново")
        return await spotify.fetch_account(token, (imp.auth_json or {}).get("url"))
    if imp.method == "link":
        url = (imp.auth_json or {}).get("url") or ""
        if imp.source == "spotify":
            return await spotify.fetch_link(url, fresh=imp.started_at is not None)
        return await yandex.fetch_link(url)
    login = imp.account if imp.method == "profile" else None
    if login is None and not token:
        raise SourceError("Вход в Яндекс Музыку не сохранён — войдите заново")
    return await yandex.fetch(token, login, imp.connection_id)


async def store_snapshot(s: AsyncSession, imp: Import, snap: Snapshot) -> int:
    """Collections and items of the snapshot; a repeated fetch (sync) keeps what it had, adds what is new, follows
    the new order and drops what left the service. Returns the number of new rows."""
    if snap.account and imp.method != "profile":
        imp.account = snap.account
    if connection := await integrations.import_connection(s, imp):
        connection.account = snap.account or connection.account
        connection.plan = snap.plan if snap.plan is not None else connection.plan
        connection.checked_at = utcnow()
        connection.state = "connected"
        if snap.account_subject:
            imp.options_json = {**(imp.options_json or {}), "account_subject": snap.account_subject}
    colls = {c.external_id: c for c in (await s.execute(
        select(ImportCollection).where(ImportCollection.import_id == imp.id))).scalars()}
    fresh = 0
    for pos, sc in enumerate(snap.collections):
        coll = colls.get(sc.external_id)
        if coll is None:
            kind = "playlist" if sc.kind == "likes" and (imp.options_json or {}).get("copy_likes") is False else sc.kind
            coll = ImportCollection(import_id=imp.id, kind=kind, external_id=sc.external_id, title=sc.title,
                                    selected=sc.selected)
            s.add(coll)
            await s.flush()
        coll.title, coll.position, coll.cover_url = sc.title, pos, sc.cover_url
        old = {i.external_id: i for i in (await s.execute(
            select(ImportItem).where(ImportItem.collection_id == coll.id))).scalars()}
        seen: set[str] = set()
        for ipos, si in enumerate(sc.items):
            seen.add(si.external_id)
            it = old.get(si.external_id)
            if it is None:
                it = ImportItem(import_id=imp.id, collection_id=coll.id, external_id=si.external_id, raw_json=si.raw,
                                status="pending")
                s.add(it)
                fresh += 1
                if sc.kind in ("likes", "playlist", "dislikes"):
                    lib = await owned_track(s, si.raw, source_key=(imp.source, si.external_id))
                    if lib is not None:
                        it.match, it.track_id, it.score = "owned", lib.id, 1.0
            elif it.status == "skipped" and (it.raw_json or {}).get("removed"):
                it.status, it.raw_json = "pending", si.raw
            it.position = ipos
        for ext, it in old.items():
            if ext not in seen and it.status != "skipped":
                it.status, it.raw_json = "skipped", {**(it.raw_json or {}), "removed": True}
    await s.flush()
    return fresh


FETCH_LIMIT_S = 10 * 60


@handler("import_fetch")
async def handle_fetch(job: Job) -> None:
    import_id = int(job.payload_json["import_id"])
    async with session_scope() as s:
        imp = await s.get(Import, import_id)
        if imp is None or imp.status not in ("fetching", "running", "done"):
            return
    try:
        # a collection read for longer than this is not waited for: the import says so and can be begun again
        snap = await asyncio.wait_for(fetch_snapshot(imp), FETCH_LIMIT_S)
    except TimeoutError:
        await set_status(import_id, "failed" if imp.started_at is None else imp.status,
                         error=f"Коллекцию не удалось прочитать за {FETCH_LIMIT_S // 60} минут — попробуйте ещё раз")
        return
    except SourceError as e:
        await set_status(import_id, "failed" if imp.started_at is None else imp.status, error=str(e))
        return
    async with session_scope() as s:
        imp = await s.get(Import, import_id)
        if imp is None:
            return
        fresh = await store_snapshot(s, imp, snap)
        imp.error = None
        if imp.started_at is None:
            imp.status = "preview"
        else:  # «Обновить»: the new rows go the way the first ones went
            imp.status, imp.finished_at = "running", None
            await enqueue(s, "import_resolve", {"import_id": imp.id}, priority=PRIORITY_IMPORT)
    log.info("import %s: fetched %s collections, %s new rows", import_id, len(snap.collections), fresh)
    notify()
    publish(imp)


@on_final_failure("import_fetch")
async def _fetch_failed(job: Job, exc: Exception) -> None:
    await set_status(int(job.payload_json["import_id"]), "failed", error=f"Не удалось прочитать коллекцию: {exc}"[:500])


@on_final_failure("import_resolve")
@on_final_failure("import_finish")
async def _transfer_failed(job: Job, exc: Exception) -> None:
    async with session_scope() as s:
        imp = await s.get(Import, int(job.payload_json["import_id"]), with_for_update={"key_share": True})
        if imp is None or imp.status != "running":
            return
        imp.status = "failed"
        imp.error = "Перенос прервался после нескольких попыток"
        imp.finished_at = utcnow()
    publish(imp)
