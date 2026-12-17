"""Download queue API (FR-3)."""

from __future__ import annotations

from pathlib import Path
from tempfile import mkdtemp

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app import listen, quotas
from app.api.schemas.common import QueuedOut, RemovedOut
from app.api.schemas.downloads import DownloadGroupIn, DownloadIdsIn, DownloadLinkIn, RetryIn
from app.auth import current_user
from app.config import get_settings
from app.db import get_session
from app.events import bus
from app.jobs import download_list, download_requests
from app.jobs.download_items import item_links, item_out
from app.jobs.queue import enqueue, notify
from app.jobs.schemas import (
    DownloadBatchOut,
    DownloadIn,
    DownloadItemOut,
    DownloadsOverviewOut,
)
from app.library.importer import cleanup_dir
from app.library.owned import ACTIVE_STATUSES
from app.listen import copies, state
from app.models.accounts import User
from app.models.downloads import DownloadItem
from app.providers import page_links
from app.providers.base import Candidate, TrackQuery, file_ref

router = APIRouter(prefix="/api/downloads", tags=["downloads"])


@router.post("", response_model=DownloadBatchOut)
async def create(body: DownloadIn, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    if not (body.items or body.track_refs or body.album_ref or body.artist_ref):
        raise HTTPException(400, "Нечего скачивать")
    await quotas.check_download_quota(s, user)
    origin = "search" if body.items and all(i.candidate for i in body.items) else "catalog"
    out = await download_requests.create_batch(s, user, body, origin=origin)
    await s.commit()
    notify()
    return out


@router.get("", response_model=list[DownloadItemOut])
async def list_items(status: str | None = None, limit: int = Query(100, le=5000), quiet: bool = True,
                     group: str | None = None, before: int | None = None,
                     user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """The user's downloads, the newest first. `quiet` false: without the ones nobody asked for (`owned.quiet`: a
    transfer's, a mix's, the wave's, a better file's) — what «Загрузки» shows; a transfer alone has thousands.
    `group`: only one group of the overview; `before`: the ones older than this id (the next page)."""
    rows = await download_list.items(s, user, status=status, limit=limit, quiet=quiet, group=group, before=before)
    links = await item_links(s, rows)
    return [item_out(r, links=links[r.id]) for r in rows]


@router.get("/overview", response_model=DownloadsOverviewOut)
async def overview(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """«Загрузки» by group and section: how many of each are under way, need the user, are done. A transfer, a mix,
    the wave and the better files are groups of their own; the counts of a section leave out what is shown only
    while under way (`UNDER_WAY_ONLY`)."""
    return await download_list.overview(s, user)


async def _own_item(s: AsyncSession, user: User, item_id: int) -> DownloadItem:
    item = await s.get(DownloadItem, item_id)
    if item is None or item.user_id != user.id:
        raise HTTPException(404, "Загрузка не найдена")
    return item


@router.get("/{item_id}", response_model=DownloadItemOut)
async def get_item(item_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    item = await _own_item(s, user, item_id)
    out = item_out(item, detail=True, links=(await item_links(s, [item]))[item.id])
    await state.remember_files([*(out.candidates or []), *([out.chosen] if out.chosen else [])])
    return out


@router.post("/items/{item_id}/check-link", response_model=Candidate)
async def check_link(item_id: int, body: DownloadLinkIn, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")):
    item = await _own_item(s, user, item_id)
    q = TrackQuery(**item.query_json["query"])
    candidate = await page_links.candidate_from_url(body.url, q)
    await state.remember_files([candidate])
    return candidate


async def _selected_candidate(item: DownloadItem, body: RetryIn) -> Candidate | None:
    if body.candidate_index is not None:
        cands = item.candidates_json or []
        if not 0 <= body.candidate_index < len(cands):
            raise HTTPException(400, "Нет такого варианта")
        return Candidate(**cands[body.candidate_index])
    if body.candidate_ref:
        for data in item.candidates_json or []:
            if file_ref(data["provider"], data["provider_id"]) == body.candidate_ref:
                return Candidate(**data)
        if state.is_file_ref(body.candidate_ref) and (candidate := await listen.file_candidate(body.candidate_ref)):
            return candidate
        raise HTTPException(404, "Файл не найден: повторите поиск или проверку ссылки")
    if body.url:
        q = TrackQuery(**item.query_json["query"])
        return await page_links.candidate_from_url(body.url, q)
    return None


@router.get("/items/{item_id}/prepared", response_model=list[str])
async def prepared(item_id: int, ref: str | None = Query(default=None, max_length=300),
                   user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    item = await _own_item(s, user, item_id)
    refs = [file_ref(c["provider"], c["provider_id"]) for c in item.candidates_json or []]
    if ref and state.is_file_ref(ref):
        refs.append(ref)
    return [key for key in dict.fromkeys(refs) if copies.prepared_file(key)]


@router.post("/items/{item_id}/prepare", response_model=str)
async def prepare(item_id: int, body: RetryIn, user: User = Depends(current_user),
                  s: AsyncSession = Depends(get_session, scope="function")):
    item = await _own_item(s, user, item_id)
    candidate = await _selected_candidate(item, body)
    if candidate is None:
        raise HTTPException(400, "Не указан файл")
    # Release the database transaction while waiting for the source.
    await s.commit()
    try:
        await copies.prepare_file(candidate)
    except state.ListenError as e:
        raise HTTPException(e.status, str(e)) from e
    return file_ref(candidate.provider, candidate.provider_id)


@router.post("/items/{item_id}/retry", response_model=DownloadItemOut)
async def retry(item_id: int, body: RetryIn, user: User = Depends(current_user),
                s: AsyncSession = Depends(get_session, scope="function")):
    item = await _own_item(s, user, item_id)
    if item.status in ("searching", "downloading", "tagging", "importing"):
        raise HTTPException(409, "Загрузка ещё идёт")
    status = item.status
    candidate = await _selected_candidate(item, body)
    chosen = candidate.model_dump(mode="json") if candidate else None
    query = dict(item.query_json or {})
    query.pop("attachment_file", None)
    query.pop("selected_file", None)
    if candidate is not None:
        query["selected_file"] = True
    payload: dict = {"item_id": item.id}
    if candidate is None and await download_list.owned_already(s, item):
        await s.commit()
        out = item_out(item)
        bus.publish(user.id, "download", out.model_dump(mode="json"))
        return out
    folder: Path | None = None
    committed = False
    try:
        if candidate and (query.get("meta") or {}).get("track_id"):
            if status in ACTIVE_STATUSES or status == "done":
                raise HTTPException(409, "Привязка файла уже выполняется или завершена")
            ref = file_ref(candidate.provider, candidate.provider_id)
            root = get_settings().staging_dir
            root.mkdir(parents=True, exist_ok=True)
            folder = Path(mkdtemp(prefix="attach-", dir=root))
            path = await copies.stage_prepared_file(ref, folder)
            payload["prepared_file"] = path.relative_to(root).as_posix()
            query["attachment_file"] = payload["prepared_file"]
            if not await download_list.claim(s, item, status, chosen=chosen, query=query):
                raise HTTPException(409, "Загрузка уже изменилась")
        else:
            item.query_json = query
            item.chosen_candidate_json = chosen
            item.status, item.error, item.progress = "queued", None, 0
        await enqueue(s, "download_item", payload)
        await s.commit()
        committed = True
    except state.ListenError as e:
        raise HTTPException(e.status, str(e)) from e
    finally:
        if not committed and folder is not None:
            cleanup_dir(folder)
    notify()
    out = item_out(item)
    bus.publish(user.id, "download", out.model_dump(mode="json"))
    return out


@router.post("/items/{item_id}/cancel", response_model=DownloadItemOut)
async def cancel(item_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    item = await _own_item(s, user, item_id)
    if item.status != "done":
        item.status = "cancelled"
    await s.flush()
    out = item_out(item)
    bus.publish(user.id, "download", out.model_dump(mode="json"))
    return out


@router.post("/remove")
async def remove(body: DownloadIdsIn, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")) -> RemovedOut:
    """«Убрать»: the downloads leave the list. One that is not finished is cancelled first — it will not be
    downloaded, and a playlist that waited for it goes on without it; a finished one's track stays in the library.
    The rows are kept: a playlist's order, an import and a mix lean on them."""
    items = await download_list.own_items(s, user, body.ids)
    for item in items:
        if item.status != "done" and item.status != "cancelled":
            item.status = "cancelled"
        item.hidden = True
    await s.commit()
    for item in items:
        bus.publish(user.id, "download", item_out(item).model_dump(mode="json"))
    return RemovedOut(removed=len(items))


@router.post("/retry")
async def retry_many(body: DownloadIdsIn, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")) -> QueuedOut:
    """«Повторить» for several downloads at once: each is looked for again, as with its own ↻."""
    items = [x for x in await download_list.own_items(s, user, body.ids) if x.status in download_list.RETRIABLE]
    owned = 0
    for item in items:
        if await download_list.owned_already(s, item):
            owned += 1
            continue
        query = dict(item.query_json or {})
        query.pop("attachment_file", None)
        query.pop("selected_file", None)
        item.query_json = query
        item.chosen_candidate_json, item.status, item.error, item.progress = None, "queued", None, 0
        await enqueue(s, "download_item", {"item_id": item.id})
    await s.commit()
    notify()
    for item in items:
        bus.publish(user.id, "download", item_out(item).model_dump(mode="json"))
    return QueuedOut(queued=len(items) - owned)


@router.post("/retry-group")
async def retry_group(body: DownloadGroupIn, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")) -> QueuedOut:
    """«Повторить все» of a group: each of its downloads that failed or waits for a file is looked for again."""
    ids = await download_list.retriable(s, user, body.group)
    if not ids:
        return QueuedOut(queued=0)
    return await retry_many(DownloadIdsIn(ids=ids[:5000]), user, s)


@router.post("/clear")
async def clear(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> RemovedOut:
    """The finished and the cancelled ones leave the list (the tracks stay in the library)."""
    return RemovedOut(removed=await download_list.clear(s, user))
