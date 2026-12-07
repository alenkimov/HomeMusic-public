"""Search HTTP router: delegates search logic to `app.search` and history to `app.recent_searches`."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import recent_searches
from app import search as search_domain
from app.api.progress import progress_stream
from app.api.schemas.auth import SearchHistoryOut, SearchRecentIn, SearchRecentOut
from app.api.schemas.catalog import (
    CatalogPlaylistOut,
    CoverSearchOut,
    ProviderSearchOut,
    SearchMineOut,
    SearchOut,
    SearchTracksOut,
)
from app.api.schemas.common import OkOut
from app.auth import current_user
from app.catalog.asking import EmitProgress
from app.db import get_session, session_scope
from app.events import bus
from app.models.accounts import SearchHistory, User

router = APIRouter(prefix="/api/search", tags=["search"])

HISTORY_LIMIT = 30  # the lines of «Недавнее» that are shown


def _recent_out(r: SearchHistory) -> SearchRecentOut:
    return SearchRecentOut(key=r.key, kind=r.kind, title=r.title, subtitle=r.subtitle, ref=r.ref, cover_url=r.cover_url,
                           link=r.link)


@router.get("/history", response_model=SearchHistoryOut)
async def search_history(response: Response, user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return SearchHistoryOut(items=[_recent_out(r) for r in await recent_searches.recent(s, user.id, HISTORY_LIMIT)])


@router.post("/history")
async def remember_search(body: SearchRecentIn, user: User = Depends(current_user),
                          s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    """A result was opened, or a query asked for with Enter: it goes to the top of «Недавнее» (once — the same
    thing again only moves up)."""
    await recent_searches.remember(s, user.id, kind=body.kind, title=body.title, subtitle=body.subtitle, ref=body.ref,
                                  cover_url=body.cover_url, link=body.link)
    await s.commit()
    bus.publish(user.id, "search_history", {})
    return OkOut()


@router.delete("/history")
async def clear_search_history(key: str | None = Query(None, max_length=1024), user: User = Depends(current_user),
                               s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    """All of «Недавнее», or the one line `key`."""
    await recent_searches.forget(s, user.id, key)
    await s.commit()
    bus.publish(user.id, "search_history", {})
    return OkOut()


@router.get("", response_model=SearchOut)
async def search(q: str = Query(min_length=1), user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")):
    return await search_domain.catalog_search(q.strip(), user, s)


@router.get("/stream", response_class=StreamingResponse)
async def search_stream(q: str = Query(min_length=1, max_length=512), scope: search_domain.SearchScope = "catalog",
                        user: User = Depends(current_user)):
    """One connection for live source statuses and the results already available."""
    async def run(emit: EmitProgress) -> SearchOut | ProviderSearchOut:
        if scope == "catalog":
            async with session_scope() as s:
                return await search_domain.catalog_search(q.strip(), user, s, emit)
        return await search_domain.file_search(q.strip(), search_domain.provider_names(scope), emit)

    return progress_stream(run, "Не удалось завершить поиск")


@router.get("/spotify/playlist/{id_}", response_model=CatalogPlaylistOut)
async def spotify_playlist(id_: str, user: User = Depends(current_user),
                           s: AsyncSession = Depends(get_session, scope="function")):
    try:
        return await search_domain.spotify_playlist(s, id_, user.id)
    except search_domain.SearchError as error:
        raise HTTPException(error.status, error.detail) from error


@router.get("/mine", response_model=SearchMineOut)
async def search_mine(q: str = Query(min_length=1), user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    """The search of «Библиотека»: what the listener keeps and nothing else — the artists they follow, by their
    names in every spelling, and the tracks of their playlists and of «Любимое», with a file or without one, as the
    search of the library reads them (Cyrillic and Latin as one, other names of a track). No releases: a release
    is not kept as such."""
    return await search_domain.search_mine(s, user, q)


@router.get("/tracks", response_model=SearchTracksOut)
async def search_tracks(q: str = Query(min_length=1), offset: int = Query(0, ge=0),
                        limit: int = Query(search_domain.TRACK_PAGE, ge=1, le=100), user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    """Catalog tracks for the manual picker and for the next pages of the main search."""
    try:
        return await search_domain.search_tracks_page(s, q, offset, limit, user.id)
    except search_domain.SearchError as error:
        raise HTTPException(error.status, error.detail) from error


@router.get("/providers", response_model=ProviderSearchOut)
async def search_providers(request: Request, q: str = Query(min_length=1), provider: str | None = None,
                           group: Literal["sources", "reuploads"] | None = None,
                           user: User = Depends(current_user)):
    """Raw downloadable files. "Artist - Title" is split for ranking; otherwise results keep provider order.
    `group`: only the regular sources, or only re-uploads by small channels (slower: SoundCloud takes seconds).
    Each file can then be listened to and downloaded by its ref "file:<provider>:<provider_id>" (`app.listen`).
    NDJSON clients get each service's state as it answers, and the files found so far (`progress_stream`)."""
    names = [provider] if provider else search_domain.provider_names(group)
    if "application/x-ndjson" not in request.headers.get("accept", ""):
        return await search_domain.file_search(q, names)

    async def run(emit: EmitProgress) -> ProviderSearchOut:
        return await search_domain.file_search(q, names, emit)

    return progress_stream(run, "Не удалось завершить поиск файлов")


@router.get("/covers", response_model=CoverSearchOut)
async def search_covers(q: str = Query(min_length=1, max_length=512), album: bool = False,
                        user: User = Depends(current_user)):
    """Artwork from the library, catalogs and the same provider search as the file picker."""
    return await search_domain.search_covers(q, album=album)


@router.get("/covers/{key}", response_class=Response)
async def cover_image(key: str, user: User = Depends(current_user)):
    """Serve and measure an image from a search result. The caller supplies a result key."""
    try:
        img = await search_domain.load_cover_image(key)
    except search_domain.SearchError as error:
        raise HTTPException(error.status, error.detail) from error
    return Response(img.data, media_type=img.mime, headers={
        "X-Cover-Width": str(img.width), "X-Cover-Height": str(img.height), "X-Cover-Format": img.format,
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })
