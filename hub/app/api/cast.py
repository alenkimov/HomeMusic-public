"""Chromecast endpoints: signed stream/cover URL minting + cookie-free CORS media endpoints."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app import activity, cast, links, listen, now_playing
from app.api.listen import accel_path
from app.auth import current_user
from app.db import get_session
from app.imports import core
from app.listen import ahead as listen_ahead
from app.listen import resolve as listen_resolve
from app.listen import state
from app.models.accounts import User
from app.schema import Schema

router = APIRouter(prefix="/api/cast", tags=["cast"])


class CastMediaIn(Schema):
    ref: str = Field(min_length=1, max_length=128)
    title: str | None = Field(default=None, max_length=512)
    artist: str | None = Field(default=None, max_length=512)
    album: str | None = Field(default=None, max_length=512)
    cover_url: str | None = Field(default=None, max_length=1024)
    track_id: int | None = Field(default=None, ge=1)


class CastMediaOut(Schema):
    stream_url: str
    cover_url: str | None = None
    content_type: str
    title: str
    artist: str
    album: str | None = None
    duration_s: float | None = None


def _public_origin(request: Request) -> str:
    if configured := links.public_origin():
        return configured.rstrip("/")
    proto = request.url.scheme or "https"
    host = request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}".rstrip("/") if host else ""


@router.post("/media", response_model=CastMediaOut)
async def prepare_media(
    body: CastMediaIn,
    request: Request,
    user: User = Depends(current_user),
) -> CastMediaOut:
    """Resolve the track and return short-lived HMAC-signed HTTPS URLs for Chromecast playback."""
    try:
        choice = await listen_resolve.choose(body.ref)
    except state.ListenError as e:
        raise HTTPException(e.status, str(e)) from e

    origin = _public_origin(request)
    audio_tok = cast.sign_token(user.id, "audio", choice.ref)
    stream_url = f"{origin}/api/cast/stream?token={quote(audio_tok, safe='')}"

    cover_url: str | None = None
    if body.cover_url or body.track_id:
        cover_tok = cast.sign_token(user.id, "cover", body.cover_url or "", track_id=body.track_id)
        cover_url = f"{origin}/api/cast/cover?token={quote(cover_tok, safe='')}"

    hint = str(choice.path or choice.local or "")
    return CastMediaOut(
        stream_url=stream_url,
        cover_url=cover_url,
        content_type=cast.content_type_for_choice(hint or None),
        title=(body.title or choice.title or "").strip(),
        artist=(body.artist or choice.artist or "").strip(),
        album=(body.album or "").strip() or None,
        duration_s=float(choice.duration_s) if choice.duration_s is not None else None,
    )


@router.options("/stream", response_class=Response)
async def stream_options() -> Response:
    return Response(status_code=204, headers={**cast.CAST_CORS_HEADERS, "Access-Control-Max-Age": "86400"})


@router.options("/cover", response_class=Response)
async def cover_options() -> Response:
    return Response(status_code=204, headers={**cast.CAST_CORS_HEADERS, "Access-Control-Max-Age": "86400"})


@router.get("/stream", response_class=Response)
async def stream(token: str, request: Request) -> Response:
    """Cookie-free audio stream verified by short-lived HMAC token, with full CORS headers for Cast."""
    grant = cast.verify_token(token, "audio")
    if grant is None:
        raise HTTPException(403, "Ссылка для Chromecast устарела или недействительна")
    activity.note()
    rng = request.headers.get("range") or ""
    try:
        m = await listen.open_media(grant.target, rng or None, ahead=False, quality=None, cant=cast.CAST_CANT, can=frozenset())
    except state.ListenError as e:
        raise HTTPException(e.status, str(e)) from e
    if m.choice.kind == "full" and (not rng or rng.startswith("bytes=0-")):
        await core.listened(grant.user_id, grant.target)

    cors = cast.CAST_CORS_HEADERS
    if m.path is not None:
        media_type = m.media_type or listen_ahead.local_media_type(m.path)
        if (inner := accel_path(request, m.path)) is not None:
            return Response(
                status_code=200,
                headers={
                    "Cache-Control": "no-store",
                    **cors,
                    "X-Accel-Redirect": inner,
                    "Content-Type": media_type,
                },
            )
        return FileResponse(m.path, media_type=media_type, headers={"Cache-Control": "no-store", **cors})

    headers = {**m.headers, "accept-ranges": "bytes", "cache-control": "no-store", **cors}
    if m.body is None:
        return Response(status_code=m.status, headers=headers)
    return StreamingResponse(
        m.body,
        status_code=m.status,
        headers=headers,
        media_type=m.media_type,
        background=BackgroundTask(m.close) if m.close else None,
    )


@router.get("/cover", response_class=Response)
async def cover(
    token: str,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> Response:
    """Cookie-free cover image verified by short-lived HMAC token, with CORS headers for Cast."""
    grant = cast.verify_token(token, "cover")
    if grant is None:
        raise HTTPException(403, "Ссылка на обложку для Chromecast устарела")
    loaded = await now_playing.load_cover_bytes(s, grant.target or None, grant.track_id, size=600)
    if loaded is None:
        raise HTTPException(404, "Нет обложки")
    data, mime = loaded
    return Response(
        data,
        media_type=mime,
        headers={**cast.CAST_CORS_HEADERS, "Cache-Control": "public, max-age=3600"},
    )
