"""HTTP API for official YouTube music video discovery, Hub-cached MP4 streaming, and thumbnails."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response

from app import activity, music_videos
from app.api.listen import accel_path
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
    stream_url: str | None = None
    ready: bool = False
    source: str | None = None


class MusicVideoPrepareOut(Schema):
    youtube_id: str
    ready: bool
    stream_url: str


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
        stream_url=res.stream_url,
        ready=res.ready,
        source=res.source,
    )


@router.post("/prepare/{youtube_id}", response_model=MusicVideoPrepareOut)
async def prepare(
    youtube_id: str,
    user: User = Depends(current_user),
) -> MusicVideoPrepareOut:
    """Download and cache the HD 720p MP4 clip on the Hub before opening the player."""
    try:
        vid = music_videos.validate_youtube_id(youtube_id)
        await music_videos.prepare_clip(vid, require_cached=not user.is_admin)
    except music_videos.ValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ExternalError as exc:
        raise http_error(exc, "youtube") from exc
    return MusicVideoPrepareOut(
        youtube_id=vid,
        ready=True,
        stream_url=f"/api/video/stream/{vid}",
    )


@router.get("/stream/{youtube_id}", response_class=Response)
async def stream(
    youtube_id: str,
    request: Request,
    user: User = Depends(current_user),
) -> Response:
    """Stream a Hub-cached MP4 music video, handing byte-range delivery off to Caddy when available."""
    activity.note()
    try:
        vid = music_videos.validate_youtube_id(youtube_id)
        path = await music_videos.prepare_clip(vid, require_cached=not user.is_admin)
    except music_videos.ValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ExternalError as exc:
        raise http_error(exc, "youtube") from exc
    if (inner := accel_path(request, path)) is not None:
        return Response(
            status_code=200,
            headers={
                "Cache-Control": "private, no-store",
                "X-Accel-Redirect": inner,
                "Content-Type": "video/mp4",
            },
        )
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, no-store"})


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
