"""Public «Now Playing» JSON API, embeddable SVG banner, and authenticated user settings/reporter."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import links, now_playing, now_playing_svg
from app.api.schemas.common import OkOut
from app.auth import current_user
from app.db import get_session
from app.models.accounts import User
from app.schema import Schema

router = APIRouter(tags=["now-playing"])

_PUBLIC_CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
}


class NowPlayingSettingsOut(Schema):
    enabled: bool
    token: str
    json_path: str
    svg_path: str


class NowPlayingSettingsIn(Schema):
    enabled: bool | None = None
    regenerate: bool = False


class NowPlayingReportIn(Schema):
    playing: bool
    artist: str | None = Field(default=None, max_length=512)
    title: str | None = Field(default=None, max_length=512)
    album: str | None = Field(default=None, max_length=512)
    cover_url: str | None = Field(default=None, max_length=1024)
    track_id: int | None = Field(default=None, ge=1)
    ref: str | None = Field(default=None, max_length=128)
    position_s: float | None = Field(default=None, ge=0, le=86400)
    duration_s: float | None = Field(default=None, ge=0, le=86400)
    source: str = Field(default="web", max_length=32)
    cleared: bool = False


class PublicStatusOut(Schema):
    playing: bool
    artist: str | None = None
    title: str | None = None
    album: str | None = None
    cover_url: str | None = None
    position_s: float | None = None
    duration_s: float | None = None
    updated_at: str | None = None
    played_at: str | None = None
    source: str | None = None


def _settings_out(cfg: now_playing.NowPlayingConfig) -> NowPlayingSettingsOut:
    return NowPlayingSettingsOut(
        enabled=cfg.enabled,
        token=cfg.token,
        json_path=f"/api/status/{cfg.token}",
        svg_path=f"/api/status/{cfg.token}/banner.svg",
    )


def _public_origin(request: Request) -> str:
    if configured := links.public_origin():
        return configured.rstrip("/")
    proto = request.url.scheme or "https"
    host = request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}".rstrip("/") if host else ""


@router.get("/api/now-playing/settings", response_model=NowPlayingSettingsOut)
async def get_settings(
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> NowPlayingSettingsOut:
    return _settings_out(await now_playing.get_config(s, user.id))


@router.post("/api/now-playing/settings", response_model=NowPlayingSettingsOut)
async def update_settings(
    body: NowPlayingSettingsIn,
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> NowPlayingSettingsOut:
    cfg = await now_playing.update_config(s, user.id, enabled=body.enabled, regenerate=body.regenerate)
    return _settings_out(cfg)


@router.post("/api/now-playing/report", response_model=OkOut)
async def report_status(body: NowPlayingReportIn, user: User = Depends(current_user)) -> OkOut:
    now_playing.report_live(
        user.id,
        playing=body.playing,
        artist=body.artist,
        title=body.title,
        album=body.album,
        cover_url=body.cover_url,
        track_id=body.track_id,
        ref=body.ref,
        position_s=body.position_s,
        duration_s=body.duration_s,
        source=body.source,
        cleared=body.cleared,
    )
    return OkOut()


@router.get("/api/status/{token}", response_model=PublicStatusOut)
async def public_status(
    token: str,
    request: Request,
    response: Response,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> PublicStatusOut:
    user_id = await now_playing.resolve_token(s, token)
    if user_id is None:
        raise HTTPException(404, "Статус не найден или выключен")
    view = await now_playing.current_status(s, user_id)
    for k, v in _PUBLIC_CORS.items():
        response.headers[k] = v
    response.headers["Cache-Control"] = "no-store"
    cover_url: str | None = None
    if view.cover_hash:
        origin = _public_origin(request)
        cover_url = f"{origin}/api/status/{token}/cover?v={view.cover_hash}"
    return PublicStatusOut(
        playing=view.playing,
        artist=view.artist,
        title=view.title,
        album=view.album,
        cover_url=cover_url,
        position_s=view.position_s,
        duration_s=view.duration_s,
        updated_at=view.updated_at.isoformat() if view.updated_at else None,
        played_at=view.played_at.isoformat() if view.played_at else None,
        source=view.source,
    )


@router.get("/api/status/{token}/cover", response_class=Response)
async def public_cover(
    token: str,
    size: int = Query(300, ge=64, le=600),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> Response:
    user_id = await now_playing.resolve_token(s, token)
    if user_id is None:
        raise HTTPException(404, "Статус не найден или выключен")
    view = await now_playing.current_status(s, user_id)
    loaded = await now_playing.load_cover_bytes(s, view.cover_source, view.track_id, size=size)
    if loaded is None:
        raise HTTPException(404, "Нет обложки")
    data, mime = loaded
    return Response(
        data,
        media_type=mime,
        headers={**_PUBLIC_CORS, "Cache-Control": "no-cache, max-age=0"},
    )


@router.get("/api/status/{token}/banner.svg", response_class=Response)
async def public_banner(
    token: str,
    theme: Literal["dark", "light"] = "dark",
    compact: bool = False,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> Response:
    user_id = await now_playing.resolve_token(s, token)
    if user_id is None:
        raise HTTPException(404, "Статус не найден или выключен")
    view = await now_playing.current_status(s, user_id)
    loaded = await now_playing.load_cover_bytes(s, view.cover_source, view.track_id, size=112)
    svg = now_playing_svg.render_banner_svg(
        user_id,
        view,
        cover_bytes=loaded[0] if loaded else None,
        cover_mime=loaded[1] if loaded else "image/jpeg",
        theme=theme,
        compact=compact,
    )
    return Response(
        svg,
        media_type="image/svg+xml; charset=utf-8",
        headers={**_PUBLIC_CORS, "Cache-Control": "no-cache, max-age=0"},
    )
