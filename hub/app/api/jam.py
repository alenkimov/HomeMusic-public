"""HTTP endpoints for Group Jam («Слушать вместе») rooms."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from app.api.playback_devices import DeviceId
from app.auth import current_user
from app.events import bus
from app.jam import JamAnchor, JamRoomOut, JamSummaryOut, JamTrack, jam_manager
from app.models.accounts import User
from app.schema import Schema

router = APIRouter(prefix="/api/jam", tags=["jam"])


class JamCreateIn(Schema):
    device_id: DeviceId
    anchor: JamAnchor | None = None


class JamDeviceIn(Schema):
    device_id: DeviceId


class JamSyncIn(Schema):
    device_id: DeviceId
    anchor: JamAnchor


class JamQueueAddIn(Schema):
    device_id: DeviceId
    track: JamTrack


class JamRoomsOut(Schema):
    rooms: list[JamSummaryOut] = Field(default_factory=list)


def _publish_room(users: set[int], event: str, payload: dict) -> None:
    for uid in users:
        bus.publish(uid, event, payload)


@router.get("/rooms", response_model=JamRoomsOut)
async def list_rooms(user: User = Depends(current_user)) -> JamRoomsOut:
    return JamRoomsOut(rooms=jam_manager.list_rooms())


@router.get("/{code}", response_model=JamRoomOut)
async def get_room(code: str, user: User = Depends(current_user)) -> JamRoomOut:
    room = jam_manager.get(code)
    if room is None:
        raise HTTPException(404, "Комната Джема не найдена")
    return room


@router.post("", response_model=JamRoomOut)
async def create_room(body: JamCreateIn, user: User = Depends(current_user)) -> JamRoomOut:
    try:
        room, users = jam_manager.create(
            user_id=user.id,
            username=user.nd_username,
            device_id=body.device_id,
            anchor=body.anchor,
        )
    except ValueError as exc:
        raise HTTPException(429, str(exc)) from exc
    _publish_room(users, "jam_update", {"room": room.model_dump(mode="json")})
    return room


@router.post("/{code}/join", response_model=JamRoomOut)
async def join_room(code: str, body: JamDeviceIn, user: User = Depends(current_user)) -> JamRoomOut:
    res = jam_manager.join(code, user_id=user.id, username=user.nd_username, device_id=body.device_id)
    if res is None:
        raise HTTPException(404, "Комната Джема не найдена")
    room, users = res
    _publish_room(users, "jam_update", {"room": room.model_dump(mode="json")})
    return room


@router.post("/{code}/leave", status_code=204)
async def leave_room(code: str, body: JamDeviceIn, user: User = Depends(current_user)) -> None:
    room, users = jam_manager.leave(code, device_id=body.device_id)
    if room is None:
        _publish_room(users, "jam_update", {"code": code.strip().upper(), "room": None})
    else:
        _publish_room(users, "jam_update", {"room": room.model_dump(mode="json")})


@router.post("/{code}/sync", response_model=JamRoomOut)
async def sync_room(code: str, body: JamSyncIn, user: User = Depends(current_user)) -> JamRoomOut:
    try:
        res = jam_manager.sync(code, device_id=body.device_id, anchor=body.anchor)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    if res is None:
        raise HTTPException(404, "Комната Джема не найдена")
    room, users = res
    _publish_room(users, "jam_sync", {"room": room.model_dump(mode="json")})
    return room


@router.post("/{code}/queue", response_model=JamRoomOut)
async def queue_track(code: str, body: JamQueueAddIn, user: User = Depends(current_user)) -> JamRoomOut:
    try:
        res = jam_manager.append_track(code, device_id=body.device_id, track=body.track)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if res is None:
        raise HTTPException(404, "Комната Джема не найдена")
    room, users = res
    _publish_room(users, "jam_update", {"room": room.model_dump(mode="json")})
    return room
