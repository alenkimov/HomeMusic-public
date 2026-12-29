"""Short-lived handoffs between web players on the same Hub account."""

from time import monotonic

from fastapi import APIRouter, Depends, HTTPException, Response

from app.auth import current_user
from app.events import bus
from app.models.accounts import User
from app.playback_devices import (
    PRESENCE_SECONDS,
    TRANSFER_SECONDS,
    Answer,
    DeviceId,
    DeviceStateIn,
    Offer,
    PlaybackSnapshot,
    PlaybackTrack,
    Presence,
    PresenceOut,
    Recommendation,
    RemoteAction,
    RemoteCommandIn,
    RemotePlaybackState,
    Status,
    Transfer,
    TransferOut,
    online_user_ids,
    prune,
)
from app.playback_devices import _devices as _devices
from app.playback_devices import _transfers as _transfers
from app.playback_devices import notice as _notice

router = APIRouter(prefix="/api/playback/devices", tags=["playback"])

__all__ = [
    "PRESENCE_SECONDS",
    "TRANSFER_SECONDS",
    "Answer",
    "DeviceId",
    "DeviceStateIn",
    "Offer",
    "PlaybackSnapshot",
    "PlaybackTrack",
    "Presence",
    "PresenceOut",
    "Recommendation",
    "RemoteAction",
    "RemoteCommandIn",
    "RemotePlaybackState",
    "Status",
    "Transfer",
    "TransferOut",
    "online_user_ids",
    "router",
]


def _prune(now: float) -> None:
    prune(now, _devices, _transfers)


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
