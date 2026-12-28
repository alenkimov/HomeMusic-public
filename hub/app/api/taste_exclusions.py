"""API router for per-user taste exclusions («Не учитывать во вкусе»)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import taste_exclusions
from app.auth import current_user
from app.db import get_session
from app.models.accounts import User
from app.schema import Schema

router = APIRouter(prefix="/api/taste/exclusions", tags=["mixes"])


class TasteExclusionItemOut(Schema):
    id: int
    target_type: Literal["track", "playlist"]
    target_key: str
    track_id: int | None = None
    playlist_id: int | None = None
    ref: str | None = None
    nd_song_id: str | None = None
    title: str | None = None
    artist: str | None = None
    created_at: datetime


class TasteExclusionsOut(Schema):
    playlist_ids: list[int]
    track_ids: list[int]
    refs: list[str]
    nd_song_ids: list[str]
    items: list[TasteExclusionItemOut]


class TasteTrackExclusionIn(Schema):
    excluded: bool
    track_id: int | None = None
    ref: str | None = Field(default=None, max_length=128)
    nd_song_id: str | None = Field(default=None, max_length=64)
    title: str | None = Field(default=None, max_length=512)
    artist: str | None = Field(default=None, max_length=512)


class TastePlaylistExclusionIn(Schema):
    excluded: bool


def _to_out(summary: taste_exclusions.TasteExclusionsSummary) -> TasteExclusionsOut:
    return TasteExclusionsOut(
        playlist_ids=summary.playlist_ids,
        track_ids=summary.track_ids,
        refs=summary.refs,
        nd_song_ids=summary.nd_song_ids,
        items=[
            TasteExclusionItemOut(
                id=item.id,
                target_type=item.target_type,
                target_key=item.target_key,
                track_id=item.track_id,
                playlist_id=item.playlist_id,
                ref=item.ref,
                nd_song_id=item.nd_song_id,
                title=item.title,
                artist=item.artist,
                created_at=item.created_at,
            )
            for item in summary.items
        ],
    )


@router.get("", response_model=TasteExclusionsOut)
async def get_exclusions(
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> TasteExclusionsOut:
    return _to_out(await taste_exclusions.list_exclusions(s, user.id))


@router.put("/track", response_model=TasteExclusionsOut)
async def put_track_exclusion(
    body: TasteTrackExclusionIn,
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> TasteExclusionsOut:
    try:
        summary = await taste_exclusions.set_track_excluded(
            s,
            user.id,
            excluded=body.excluded,
            track_id=body.track_id,
            ref=body.ref,
            nd_song_id=body.nd_song_id,
            title=body.title,
            artist=body.artist,
        )
    except taste_exclusions.TasteExclusionError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    return _to_out(summary)


@router.put("/playlist/{playlist_id}", response_model=TasteExclusionsOut)
async def put_playlist_exclusion(
    body: TastePlaylistExclusionIn,
    playlist_id: int = Path(ge=1),
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> TasteExclusionsOut:
    try:
        summary = await taste_exclusions.set_playlist_excluded(
            s, user.id, playlist_id=playlist_id, excluded=body.excluded
        )
    except taste_exclusions.TasteExclusionError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    return _to_out(summary)
