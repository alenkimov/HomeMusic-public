"""Short-lived handoffs between web players on the same Hub account."""

from dataclasses import dataclass
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field, model_validator

from app.auth import current_user
from app.events import bus
from app.models.accounts import User
from app.playback_queue import QueueTrack
from app.schema import Schema

router = APIRouter(prefix="/api/playback/devices", tags=["playback"])

PRESENCE_SECONDS = 45
TRANSFER_SECONDS = 90
DeviceId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9-]{12,64}$")]
Status = Literal["offered", "completed", "cancelled"]


class Recommendation(Schema):
    label: str = Field(max_length=512)
    session: str = Field(max_length=128)


class PlaybackTrack(QueueTrack):
    queued: bool = False
    rec: Recommendation | None = None


class PlaybackSnapshot(Schema):
    queue: list[PlaybackTrack] = Field(min_length=1, max_length=20000)
    index: int = Field(ge=0)
    context: str = Field(max_length=256)
    page: str = Field(max_length=2048, pattern=r"^(?:|/(?:[^/\r\n\\][^\r\n\\]*)?)$")
    position: float = Field(ge=0, le=86400)
    autoplay: bool
    shuffle: bool
    smart: bool
    repeat: Literal["off", "all", "one"]
    originalOrder: list[int] | None = Field(default=None, max_length=20000)

    @model_validator(mode="after")
    def check_indices(self):
        size = len(self.queue)
        if self.index >= size or any(i < 0 or i >= size for i in self.originalOrder or []):
            raise ValueError("Неверная позиция в очереди")
        return self


class RemotePlaybackState(Schema):
    """Lightweight snapshot of what a device is currently playing, for Connect remote control."""

    playing: bool = False
    title: str | None = Field(default=None, max_length=300)
    artist: str | None = Field(default=None, max_length=300)
    cover_url: str | None = Field(default=None, max_length=2048)
    ref: str | None = Field(default=None, max_length=256)
    position_s: float = Field(default=0.0, ge=0, le=86400)
    duration_s: float = Field(default=0.0, ge=0, le=86400)
    volume: float = Field(default=1.0, ge=0, le=1)
    updated_at_ms: int = Field(default=0, ge=0)


class Presence(Schema):
    id: DeviceId
    name: str = Field(min_length=1, max_length=96)
    mobile: bool
    playback: RemotePlaybackState | None = None


class DeviceStateIn(Schema):
    device: DeviceId
    playback: RemotePlaybackState


RemoteAction = Literal["toggle", "play", "pause", "next", "prev", "seek", "volume", "transfer_here"]


class RemoteCommandIn(Schema):
    source: DeviceId
    target: DeviceId
    action: RemoteAction
    value: float | None = None


class Offer(Schema):
    id: DeviceId
    source: DeviceId
    target: DeviceId
    snapshot: PlaybackSnapshot


class Answer(Schema):
    device: DeviceId
    status: Literal["completed", "cancelled"]


@dataclass
class Transfer:
    offer: Offer
    source_name: str
    created: float
    status: Status = "offered"


_devices: dict[tuple[int, str], tuple[Presence, float]] = {}
_transfers: dict[tuple[int, str], Transfer] = {}


def _prune(now: float) -> None:
    for key, (_, seen) in list(_devices.items()):
        if now - seen >= PRESENCE_SECONDS:
            del _devices[key]
    for key, transfer in list(_transfers.items()):
        if now - transfer.created >= TRANSFER_SECONDS:
            del _transfers[key]


def online_user_ids() -> set[int]:
    """Users with an active playback device heartbeat right now."""
    _prune(monotonic())
    return {uid for (uid, _dev_id) in _devices}


def _notice(user_id: int) -> None:
    bus.publish(user_id, "playback_devices", {})


class TransferOut(Schema):
    """A playback being handed between two devices of the user, as one of them sees it."""

    id: DeviceId
    incoming: bool  # to this device
    status: Status
    sourceName: str
    age: float  # seconds since it was offered
    expiresIn: float
    snapshot: PlaybackSnapshot | None = None  # what to play: to the device it comes to, while it is offered


class PresenceOut(Schema):
    devices: list[Presence]  # the user's other open players
    transfers: list[TransferOut]


@router.post("/presence")
async def presence(body: Presence, response: Response, user: User = Depends(current_user)) -> PresenceOut:
    response.headers["Cache-Control"] = "no-store"
    now = monotonic()
    _prune(now)
    key = (user.id, body.id)
    first = key not in _devices
    if first and sum(uid == user.id for uid, _ in _devices) >= 24:
        raise HTTPException(429, "Слишком много открытых плееров")
    prev_entry = _devices.get(key)
    if body.playback is None and prev_entry is not None and prev_entry[0].playback is not None:
        body = body.model_copy(update={"playback": prev_entry[0].playback})
    _devices[key] = (body, now)
    if first:
        _notice(user.id)
    devices = [device for (uid, did), (device, _) in _devices.items() if uid == user.id and did != body.id]
    transfers = []
    for (uid, _), transfer in _transfers.items():
        offer = transfer.offer
        if uid != user.id or body.id not in (offer.source, offer.target):
            continue
        incoming = body.id == offer.target
        transfers.append(TransferOut(
            id=offer.id, incoming=incoming, status=transfer.status, sourceName=transfer.source_name,
            age=now - transfer.created, expiresIn=TRANSFER_SECONDS - (now - transfer.created),
            snapshot=offer.snapshot if incoming and transfer.status == "offered" else None))
    return PresenceOut(devices=devices, transfers=transfers)


@router.post("/transfers", status_code=204)
async def offer_transfer(body: Offer, user: User = Depends(current_user)):
    now = monotonic()
    _prune(now)
    key = (user.id, body.id)
    if key in _transfers:
        if _transfers[key].offer != body:
            raise HTTPException(409, "Передача уже существует")
        return
    source = _devices.get((user.id, body.source))
    if source is None or (user.id, body.target) not in _devices or body.source == body.target:
        raise HTTPException(409, "Устройство недоступно")
    participants = {body.source, body.target}
    active = [t.offer for (uid, _), t in _transfers.items() if uid == user.id and t.status == "offered"]
    if any(participants.intersection((other.source, other.target)) for other in active):
        raise HTTPException(409, "Одна из передач уже выполняется")
    _transfers[key] = Transfer(body, source[0].name, now)
    _notice(user.id)


@router.post("/transfers/{transfer_id}", status_code=204)
async def answer_transfer(transfer_id: DeviceId, body: Answer, user: User = Depends(current_user)):
    _prune(monotonic())
    transfer = _transfers.get((user.id, transfer_id))
    if transfer is None or body.device not in (transfer.offer.source, transfer.offer.target):
        raise HTTPException(404, "Передача больше недоступна")
    if body.status == "completed" and body.device != transfer.offer.target:
        raise HTTPException(409, "Воспроизведение подтверждает принимающее устройство")
    if transfer.status == body.status:
        return
    if transfer.status != "offered":
        raise HTTPException(409, "Передача уже завершена")
    transfer.status = body.status
    _notice(user.id)


@router.post("/state", status_code=204)
async def push_state(body: DeviceStateIn, user: User = Depends(current_user)):
    """Broadcast live playback state from a playing device to other devices of the same user."""
    now = monotonic()
    _prune(now)
    key = (user.id, body.device)
    entry = _devices.get(key)
    if entry is None:
        return
    updated = entry[0].model_copy(update={"playback": body.playback})
    _devices[key] = (updated, now)
    bus.publish(
        user.id,
        "playback_state",
        {"device": body.device, "playback": body.playback.model_dump(mode="json")},
    )


@router.post("/command", status_code=204)
async def send_command(body: RemoteCommandIn, user: User = Depends(current_user)):
    """Send a remote-control command (Connect) to another online device of the same user."""
    now = monotonic()
    _prune(now)
    if body.source == body.target or (user.id, body.target) not in _devices:
        raise HTTPException(409, "Устройство недоступно")
    bus.publish(
        user.id,
        "playback_command",
        {
            "source": body.source,
            "target": body.target,
            "action": body.action,
            "value": body.value,
        },
    )
