"""External Bot & App API (`/api/ext/v1/*`): scoped read-only endpoints with zero listener side-effects."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app import external_api, external_context, external_social, telegram_share_log
from app.api.listen import accel_path_async
from app.auth import ext_audio_user, ext_social_user
from app.db import get_session
from app.models.accounts import User

router = APIRouter(prefix="/api/ext/v1", tags=["external"])


@router.get("/search", response_model=external_api.ExtSearchOut)
async def ext_search(
    request: Request,
    q: str = Query(min_length=1, max_length=512),
    limit: int = Query(10, ge=1, le=30),
    user: User = Depends(ext_audio_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> external_api.ExtSearchOut:
    """Search the library and configured external catalogs without listener side-effects."""
    is_pat = bool(getattr(request.state, "is_pat", False))
    return await external_api.search_tracks(s, user, q, limit=limit, include_personal=not is_pat)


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


@router.get("/track-context", response_model=external_context.ExtTrackContextOut)
async def ext_track_context(
    ref: str | None = Query(default=None, max_length=255),
    artist: str | None = Query(default=None, max_length=512),
    title: str | None = Query(default=None, max_length=512),
    _user: User = Depends(ext_audio_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> external_context.ExtTrackContextOut:
    """Return unified lyrics excerpt, stored Russian translation, and Genius song facts/annotations (`ext:audio`)."""
    return await external_context.build_track_context(
        s,
        raw_ref=ref,
        raw_artist=artist,
        raw_title=title,
    )


@router.get("/social/squad-tastes", response_model=external_social.ExtSquadTastesOut)
async def ext_squad_tastes(
    telegram_ids: str = Query(min_length=1, max_length=1024),
    user: User = Depends(ext_social_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> external_social.ExtSquadTastesOut:
    """Return taste passports for linked group-chat members (`ext:social`, respects `User.show_stats`)."""
    return await external_social.squad_tastes(s, user, telegram_ids)


@router.get("/social/recommendations", response_model=external_social.ExtSocialRecommendationsOut)
async def ext_social_recommendations(
    telegram_ids: str = Query(min_length=1, max_length=1024),
    kind: external_social.RecommendationKind = Query("auto"),
    limit: int = Query(5, ge=1, le=30),
    user: User = Depends(ext_social_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> external_social.ExtSocialRecommendationsOut:
    """Recommend daily, weekly, overlap, or auto discoveries for group-chat members without disliked songs."""
    return await external_social.social_recommendations(
        s,
        user,
        raw_telegram_ids=telegram_ids,
        kind=kind,
        limit=limit,
    )


@router.get("/social/match-track", response_model=external_social.ExtTrackMatchOut)
async def ext_match_track(
    telegram_ids: str = Query(min_length=1, max_length=1024),
    ref: str | None = Query(default=None, max_length=255),
    artist: str | None = Query(default=None, max_length=512),
    title: str | None = Query(default=None, max_length=512),
    user: User = Depends(ext_social_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> external_social.ExtTrackMatchOut:
    """Score track/artist compatibility across group-chat members (`-1.0..1.0` + Russian reason)."""
    return await external_social.match_track_for_squad(
        s,
        user,
        raw_telegram_ids=telegram_ids,
        raw_ref=ref,
        raw_artist=artist,
        raw_title=title,
    )


@router.get("/social/recent-shares", response_model=telegram_share_log.ExtRecentSharesOut)
async def ext_recent_shares(
    chat_id: str = Query(min_length=2, max_length=32),
    since_minutes: int = Query(60, ge=1, le=10080),
    limit: int = Query(30, ge=1, le=100),
    user: User = Depends(ext_social_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> telegram_share_log.ExtRecentSharesOut:
    """Return recent HomeMusic tracks shared into `chat_id` so external bots in the same group can react."""
    return await telegram_share_log.list_recent_shares(
        s,
        user,
        chat_id=chat_id,
        since_minutes=since_minutes,
        limit=limit,
    )
