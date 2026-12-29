"""HTTP API for official YouTube music video discovery and thumbnails."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from app import music_videos
from app.auth import current_user
from app.errors import ExternalError, http_error
from app.models.accounts import User
from app.schema import Schema

router = APIRouter(prefix="/api/video", tags=["listen"])


class MusicVideoOut(Schema):
    found: bool
    youtube_id: str | None = None
    youtube_url: str | None = None
    title: str | None = None
    channel: str | None = None
    duration_s: int | None = None
    thumbnail_url: str | None = None
    direct_thumbnail_url: str | None = None
    embed_url: str | None = None
    app_url: str | None = None
    source: str | None = None


@router.get("/info", response_model=MusicVideoOut)
async def info(
    track_id: int | None = Query(None, gt=0),
    nd_song_id: str | None = Query(None, max_length=128),
    ref: str | None = Query(None, max_length=280),
    artist: str | None = Query(None, max_length=300),
    title: str | None = Query(None, max_length=300),
    duration_s: int | None = Query(None, ge=0),
    force: bool = False,
    user: User = Depends(current_user),
) -> MusicVideoOut:
    """Resolve and cache an official YouTube music video for a track."""
    res = await music_videos.discover_music_video(
        track_id=track_id,
        nd_song_id=nd_song_id,
        ref=ref,
        artist=artist,
        title=title,
        duration_s=duration_s,
        force=force and user.is_admin,
    )
    return MusicVideoOut(
        found=res.found,
        youtube_id=res.youtube_id,
        youtube_url=res.youtube_url,
        title=res.title,
        channel=res.channel,
        duration_s=res.duration_s,
        thumbnail_url=res.thumbnail_url,
        direct_thumbnail_url=res.direct_thumbnail_url,
        embed_url=res.embed_url,
        app_url=res.app_url,
        source=res.source,
    )


@router.get("/thumb/{youtube_id}", response_class=Response)
async def thumb(
    youtube_id: str,
    user: User = Depends(current_user),
) -> Response:
    """Return a Hub-proxied JPEG thumbnail for a music video."""
    try:
        data = await music_videos.fetch_thumbnail(youtube_id, require_cached=not user.is_admin)
    except music_videos.ValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ExternalError as exc:
        raise http_error(exc, "youtube") from exc
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
