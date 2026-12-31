"""API router for Genius song facts, creation stories, samples, and verified annotations."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app import song_facts
from app.auth import current_user
from app.db import get_session
from app.models.accounts import User
from app.schema import Schema

router = APIRouter(prefix="/api/song-facts", tags=["library"])


class SongFactAnnotationOut(Schema):
    fragment: str
    body: str
    verified: bool = False
    author: str | None = None
    votes: int = 0


class SongFactRelationOut(Schema):
    kind: str
    title: str
    artist: str
    url: str | None = None


class SongFactsOut(Schema):
    found: bool = False
    genius_url: str | None = None
    title: str | None = None
    artist: str | None = None
    about: str | None = None
    annotations: list[SongFactAnnotationOut] = []
    relations: list[SongFactRelationOut] = []
    sampled_in_count: int = 0
    producers: list[str] = []
    writers: list[str] = []
    recording_location: str | None = None
    release_date: str | None = None
    language: str | None = None
    translated: bool = False


def _to_out(res: song_facts.SongFactsResult) -> SongFactsOut:
    return SongFactsOut(
        found=res.found,
        genius_url=res.genius_url,
        title=res.title,
        artist=res.artist,
        about=res.about,
        annotations=[
            SongFactAnnotationOut(
                fragment=a.fragment,
                body=a.body,
                verified=a.verified,
                author=a.author,
                votes=a.votes,
            )
            for a in res.annotations
        ],
        relations=[
            SongFactRelationOut(
                kind=r.kind,
                title=r.title,
                artist=r.artist,
                url=r.url,
            )
            for r in res.relations
        ],
        sampled_in_count=res.sampled_in_count,
        producers=res.producers,
        writers=res.writers,
        recording_location=res.recording_location,
        release_date=res.release_date,
        language=res.language,
        translated=res.translated,
    )


@router.get("", response_model=SongFactsOut)
async def get_song_facts(
    request: Request,
    track_id: int | None = Query(None, gt=0, le=2_147_483_647),
    nd_song_id: str | None = Query(None, max_length=128),
    ref: str | None = Query(None, max_length=280),
    artist: str | None = Query(None, max_length=300),
    title: str | None = Query(None, max_length=300),
    force: bool = False,
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> SongFactsOut:
    is_pat = bool(getattr(request.state, "is_pat", False))
    res = await song_facts.get_song_facts(
        s,
        track_id=track_id,
        nd_song_id=nd_song_id,
        ref=ref,
        artist=artist,
        title=title,
        force=force and user.is_admin and not is_pat,
        forbid_personal_only=is_pat,
    )
    return _to_out(res)
