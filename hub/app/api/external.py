"""External Bot & App API (`/api/ext/v1/*`): scoped read-only endpoints with zero listener side-effects."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app import external_api
from app.api.listen import accel_path_async
from app.auth import ext_audio_user
from app.db import get_session
from app.models.accounts import User

router = APIRouter(prefix="/api/ext/v1", tags=["external"])


@router.get("/search", response_model=external_api.ExtSearchOut)
async def ext_search(
    q: str = Query(min_length=1, max_length=512),
    limit: int = Query(10, ge=1, le=30),
    user: User = Depends(ext_audio_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> external_api.ExtSearchOut:
    """Search the library and configured external catalogs without listener side-effects."""
    return await external_api.search_tracks(s, user, q, limit=limit)


@router.get("/resolve", response_model=external_api.ExtResolvedTrackOut)
async def ext_resolve(
    ref: str = Query(min_length=1, max_length=255),
    _user: User = Depends(ext_audio_user),
) -> external_api.ExtResolvedTrackOut:
    """Resolve and prepare an owned or ephemeral track into a Telegram-ready `.mp3` or AAC `.m4a` (`<= 50 MiB`)."""
    resolved = await external_api.resolve_track(ref, include_album_lookup=True)
    return resolved.info


async def _serve_audio(request: Request, ref: str) -> Response:
    resolved = await external_api.resolve_track(ref, include_album_lookup=False)
    base_headers = {
        "Cache-Control": "no-store",
        "Content-Disposition": external_api.content_disposition(resolved.info.filename),
        "X-HomeMusic-Transcoded": "1" if resolved.info.transcoded else "0",
        "X-HomeMusic-Listen-Kind": resolved.kind,
    }
    if resolved.source:
        base_headers["X-HomeMusic-Source"] = resolved.source
    if (inner := await accel_path_async(request, resolved.path)) is not None:
        return Response(
            status_code=200,
            headers={
                **base_headers,
                "X-Accel-Redirect": inner,
                "Content-Type": resolved.info.media_type,
                "Content-Length": str(resolved.info.size_bytes),
                "Accept-Ranges": "bytes",
            },
        )
    return FileResponse(resolved.path, media_type=resolved.info.media_type, headers=base_headers)


@router.get("/audio", response_class=Response)
async def ext_audio(
    request: Request,
    ref: str = Query(min_length=1, max_length=255),
    _user: User = Depends(ext_audio_user),
) -> Response:
    """Serve the prepared Telegram-ready `.mp3` or AAC `.m4a` via `X-Accel-Redirect` (or Range `FileResponse`)."""
    return await _serve_audio(request, ref)


@router.head("/audio", response_class=Response, include_in_schema=False)
async def ext_audio_head(
    request: Request,
    ref: str = Query(min_length=1, max_length=255),
    _user: User = Depends(ext_audio_user),
) -> Response:
    return await _serve_audio(request, ref)


@router.get("/thumb", response_class=Response)
async def ext_thumb(
    ref: str = Query(min_length=1, max_length=255),
    _user: User = Depends(ext_audio_user),
) -> Response:
    """Return a Telegram `sendAudio`-compliant baseline RGB JPEG thumbnail (`<= 320x320 px`, `<= 200 KB`)."""
    jpeg = await external_api.resolve_thumb(ref)
    if jpeg is None:
        raise HTTPException(404, "Обложка не найдена")
    return Response(
        jpeg,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )
