"""Manual playback queue shared by a user's players."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import playback_queue as queue
from app.api.schemas.common import CountOut, OkOut
from app.auth import current_user
from app.db import get_session
from app.models.accounts import User
from app.schema import Schema

router = APIRouter(prefix="/api/playback/queue", tags=["playback"])


class AppendIn(Schema):
    tracks: list[queue.QueueTrack] = Field(min_length=1, max_length=400)
    expected_user_id: queue.QueueId
    request_id: str = Field(min_length=1, max_length=48)
    finished: set[Annotated[int, Field(ge=0, lt=400)]] = Field(default_factory=set, max_length=400)
    front: bool = False


class RemoveIn(Schema):
    expected_user_id: queue.QueueId
    ids: list[queue.QueueId] = Field(default_factory=list, max_length=400)
    source_keys: list[Annotated[str, Field(pattern=r"^web:.+:[0-9]{1,3}$", max_length=64)]] = Field(default_factory=list, max_length=400)


class MoveIn(Schema):
    before_id: queue.QueueId | None = None


class ClaimIn(Schema):
    token: queue.ClaimToken


@router.get("", response_model=list[queue.QueueEntry])
async def list_queue(response: Response, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return await queue.entries(s, user.id)


@router.post("")
async def append(body: AppendIn, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")) -> CountOut:
    if body.expected_user_id != user.id:
        raise HTTPException(409, "Очередь принадлежит другому аккаунту")
    count = await queue.append(s, user.id, body.tracks, source_key=f"web:{body.request_id}", finished=body.finished, front=body.front)
    # A previous upload may have succeeded without its response reaching the device.
    removed = 0
    if body.finished and count < len(body.tracks):
        removed = await queue.remove(s, user.id, [], [f"web:{body.request_id}:{i}" for i in body.finished if i < len(body.tracks)])
    if count or removed:
        await s.commit()
        queue.publish(user.id)
    return CountOut(count=count)


@router.post("/remove")
async def remove(body: RemoveIn, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")) -> CountOut:
    if body.expected_user_id != user.id:
        raise HTTPException(409, "Очередь принадлежит другому аккаунту")
    count = await queue.remove(s, user.id, body.ids, body.source_keys)
    if count:
        await s.commit()
        queue.publish(user.id)
    return CountOut(count=count)


@router.post("/{entry_id}/move")
async def move(entry_id: queue.QueueId, body: MoveIn, user: User = Depends(current_user),
               s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    if not await queue.move(s, user.id, entry_id, body.before_id):
        raise HTTPException(409, "Очередь уже изменилась")
    await s.commit()
    queue.publish(user.id)
    return OkOut()


@router.post("/{entry_id}/claim")
async def claim(entry_id: queue.QueueId, body: ClaimIn, user: User = Depends(current_user),
                s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    return OkOut(ok=await queue.claim(s, user.id, entry_id, body.token))  # false: another device has it


@router.post("/{entry_id}/release")
async def release(entry_id: queue.QueueId, body: ClaimIn, user: User = Depends(current_user),
                  s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    await queue.release(s, user.id, entry_id, body.token)
    return OkOut()


@router.post("/{entry_id}/played")
async def played(entry_id: queue.QueueId, body: ClaimIn, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    if await queue.finish(s, user.id, entry_id, body.token):
        await s.commit()
        queue.publish(user.id)
    return OkOut()
