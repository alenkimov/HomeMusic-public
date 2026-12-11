"""Per-list shuffle preferences synced across a user's devices."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import playback_modes as modes
from app.auth import current_user
from app.db import get_session
from app.models.accounts import User
from app.models.playlists import ShuffleMode
from app.schema import Schema

router = APIRouter(prefix="/api/playback/shuffle-modes", tags=["playback"])


class ShuffleModeIn(Schema):
    list_key: str = Field(min_length=1, max_length=128)
    mode: ShuffleMode


class ShuffleModeOut(Schema):
    list_key: str
    mode: ShuffleMode


@router.get("", response_model=dict[str, ShuffleMode])
async def list_modes(response: Response, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return await modes.all_modes(s, user.id)


@router.put("", response_model=ShuffleModeOut)
async def update_mode(body: ShuffleModeIn, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")) -> ShuffleModeOut:
    try:
        key, mode = await modes.set_mode(s, user.id, body.list_key, body.mode)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    await s.commit()
    modes.publish(user.id, key, mode)
    return ShuffleModeOut(list_key=key, mode=mode)
