"""Fast DB-only batch endpoint for cached song facts, music videos, and Spotify plays."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import music_videos, track_enrichment
from app.api.music_videos import MusicVideoOut
from app.api.song_facts import SongFactsOut
from app.api.song_facts import _to_out as song_facts_to_out
from app.auth import current_user
from app.db import get_session
from app.models.accounts import User
from app.schema import Schema

router = APIRouter(prefix="/api/enrichment", tags=["listen"])


class EnrichmentBatchItemIn(Schema):
    key: str = Field(..., min_length=1, max_length=320)
    track_id: int | None = Field(default=None, gt=0)
    nd_song_id: str | None = Field(default=None, max_length=128)
    ref: str | None = Field(default=None, max_length=280)
    artist: str = Field(default="", max_length=300)
    title: str = Field(default="", max_length=300)


class EnrichmentBatchIn(Schema):
    items: list[EnrichmentBatchItemIn] = Field(default_factory=list, max_length=200)
    warm: bool = True


class EnrichmentBatchItemOut(Schema):
    track_id: int | None = None
    facts: SongFactsOut | None = None
    video: MusicVideoOut | None = None
    spotify_plays: int | None = None
    spotify_id: str | None = None
    spotify_checked: bool = False
    pending: bool = False


class EnrichmentBatchOut(Schema):
    items: dict[str, EnrichmentBatchItemOut]


def _video_to_out(res: music_videos.MusicVideoInfo) -> MusicVideoOut:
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


@router.post("/batch", response_model=EnrichmentBatchOut)
async def batch_enrichment(
    body: EnrichmentBatchIn,
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> EnrichmentBatchOut:
    """Return cached enrichment rows from PostgreSQL without performing external requests."""
    queries = [
        track_enrichment.EnrichmentQueryItem(
            key=item.key,
            track_id=item.track_id,
            nd_song_id=item.nd_song_id,
            ref=item.ref,
            artist=item.artist,
            title=item.title,
        )
        for item in body.items
    ]
    raw = await track_enrichment.read_enrichment_batch(s, queries, warm=body.warm, viewer_id=user.id)
    return EnrichmentBatchOut(
        items={
            key: EnrichmentBatchItemOut(
                track_id=res.track_id,
                facts=song_facts_to_out(res.facts) if res.facts is not None else None,
                video=_video_to_out(res.video) if res.video is not None else None,
                spotify_plays=res.spotify_plays,
                spotify_id=res.spotify_id,
                spotify_checked=res.spotify_checked,
                pending=res.pending,
            )
            for key, res in raw.items()
        }
    )
