"""In-memory playback device presence and transfer handoffs shared across HTTP and social status."""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.events import bus
from app.playback_queue import QueueTrack
from app.schema import Schema

PRESENCE_SECONDS = 45
TRANSFER_SECONDS = 90
DeviceId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9-]{12,64}$")]
Status = Literal["offered", "completed", "cancelled"]
RemoteAction = Literal["toggle", "play", "pause", "next", "prev", "seek", "volume", "transfer_here"]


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


class TransferOut(Schema):
    """A playback being handed between two devices of the user, as one of them sees it."""

    id: DeviceId
    incoming: bool
    status: Status
    sourceName: str
    age: float
    expiresIn: float
    snapshot: PlaybackSnapshot | None = None


class PresenceOut(Schema):
    devices: list[Presence]
    transfers: list[TransferOut]


_devices: dict[tuple[int, str], tuple[Presence, float]] = {}
_transfers: dict[tuple[int, str], Transfer] = {}


def prune(
    now: float,
    devices: dict[tuple[int, str], tuple[Presence, float]] | None = None,
    transfers: dict[tuple[int, str], Transfer] | None = None,
) -> None:
    target_devices = _devices if devices is None else devices
    target_transfers = _transfers if transfers is None else transfers
    for key, (_, seen) in list(target_devices.items()):
        if now - seen >= PRESENCE_SECONDS:
            del target_devices[key]
    for key, transfer in list(target_transfers.items()):
        if now - transfer.created >= TRANSFER_SECONDS:
            del target_transfers[key]


def online_user_ids() -> set[int]:
    """Users with an active playback device heartbeat right now."""
    prune(monotonic())
    return {uid for (uid, _dev_id) in _devices}


def notice(user_id: int) -> None:
    bus.publish(user_id, "playback_devices", {})
