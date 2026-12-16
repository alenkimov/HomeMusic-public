"""In-memory Group Jam («Слушать вместе») rooms on the Hub.

No database tables needed: active rooms live in memory, automatically transfer host if the host leaves,
and auto-prune after 4 hours of inactivity.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import Field

from app.schema import Schema

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # avoids ambiguous 0/O/1/I
ROOM_TTL_MS = 4 * 3600 * 1000
MAX_ROOMS = 64
MAX_QUEUE_TRACKS = 500


def now_ms() -> int:
    return int(time.time() * 1000)


class JamTrack(Schema):
    ref: str = Field(min_length=1, max_length=256)
    title: str = Field(min_length=1, max_length=300)
    artist: str = Field(default="", max_length=300)
    album: str | None = Field(default=None, max_length=300)
    cover_url: str | None = Field(default=None, max_length=2048)
    cover_small_url: str | None = Field(default=None, max_length=2048)
    duration_s: int | None = Field(default=None, ge=0, le=86400)
    nd_song_id: str | None = Field(default=None, max_length=64)
    library_track_id: int | None = None


class JamAnchor(Schema):
    track: JamTrack | None = None
    queue: list[JamTrack] = Field(default_factory=list, max_length=MAX_QUEUE_TRACKS)
    index: int = Field(default=0, ge=0)
    playing: bool = False
    position_ms: int = Field(default=0, ge=0, le=86_400_000)
    server_time_ms: int = Field(default_factory=now_ms)


class JamParticipantOut(Schema):
    user_id: int
    username: str
    device_id: str
    is_host: bool


class JamRoomOut(Schema):
    code: str
    host_user_id: int
    host_device_id: str
    host_name: str
    anchor: JamAnchor
    participants: list[JamParticipantOut]
    server_time_ms: int


class JamSummaryOut(Schema):
    code: str
    host_name: str
    participant_count: int
    track_title: str | None = None
    track_artist: str | None = None
    cover_url: str | None = None
    playing: bool = False


@dataclass
class _Participant:
    user_id: int
    username: str
    device_id: str
    joined_at_ms: int


@dataclass
class _Room:
    code: str
    host_user_id: int
    host_device_id: str
    host_name: str
    anchor: JamAnchor
    created_at_ms: int
    updated_at_ms: int
    participants: dict[str, _Participant] = field(default_factory=dict)

    def to_out(self) -> JamRoomOut:
        return JamRoomOut(
            code=self.code,
            host_user_id=self.host_user_id,
            host_device_id=self.host_device_id,
            host_name=self.host_name,
            anchor=self.anchor,
            participants=[
                JamParticipantOut(
                    user_id=p.user_id,
                    username=p.username,
                    device_id=p.device_id,
                    is_host=p.device_id == self.host_device_id,
                )
                for p in self.participants.values()
            ],
            server_time_ms=now_ms(),
        )

    def to_summary(self) -> JamSummaryOut:
        t = self.anchor.track
        return JamSummaryOut(
            code=self.code,
            host_name=self.host_name,
            participant_count=len(self.participants),
            track_title=t.title if t else None,
            track_artist=t.artist if t else None,
            cover_url=(t.cover_small_url or t.cover_url) if t else None,
            playing=self.anchor.playing,
        )

    def user_ids(self) -> set[int]:
        return {p.user_id for p in self.participants.values()}


class JamManager:
    """In-memory registry of active Group Jam rooms."""

    def __init__(self) -> None:
        self._rooms: dict[str, _Room] = {}

    def _prune(self, t_ms: int | None = None) -> None:
        now = t_ms if t_ms is not None else now_ms()
        for code, room in list(self._rooms.items()):
            if not room.participants or (now - room.updated_at_ms) >= ROOM_TTL_MS:
                del self._rooms[code]

    def _new_code(self) -> str:
        for _ in range(32):
            code = "".join(secrets.choice(_ALPHABET) for _ in range(6))
            if code not in self._rooms:
                return code
        raise RuntimeError("failed to allocate jam code")

    def list_rooms(self) -> list[JamSummaryOut]:
        self._prune()
        rooms = sorted(self._rooms.values(), key=lambda r: r.updated_at_ms, reverse=True)
        return [r.to_summary() for r in rooms]

    def get(self, code: str) -> JamRoomOut | None:
        self._prune()
        room = self._rooms.get(code.strip().upper())
        return room.to_out() if room else None

    def create(
        self,
        *,
        user_id: int,
        username: str,
        device_id: str,
        anchor: JamAnchor | None = None,
    ) -> tuple[JamRoomOut, set[int]]:
        self._prune()
        if len(self._rooms) >= MAX_ROOMS:
            raise ValueError("Слишком много активных комнат Джема")
        # Leave any previous room this device was in
        self.leave_all_for_device(device_id)
        t = now_ms()
        code = self._new_code()
        clean_anchor = (anchor or JamAnchor()).model_copy(update={"server_time_ms": t})
        room = _Room(
            code=code,
            host_user_id=user_id,
            host_device_id=device_id,
            host_name=username,
            anchor=clean_anchor,
            created_at_ms=t,
            updated_at_ms=t,
            participants={
                device_id: _Participant(
                    user_id=user_id,
                    username=username,
                    device_id=device_id,
                    joined_at_ms=t,
                )
            },
        )
        self._rooms[code] = room
        return room.to_out(), room.user_ids()

    def join(
        self,
        code: str,
        *,
        user_id: int,
        username: str,
        device_id: str,
    ) -> tuple[JamRoomOut, set[int]] | None:
        self._prune()
        key = code.strip().upper()
        room = self._rooms.get(key)
        if room is None:
            return None
        # Leave any other room first
        for other_code in list(self._rooms):
            if other_code != key and device_id in self._rooms[other_code].participants:
                self.leave(other_code, device_id=device_id)
        t = now_ms()
        room.participants[device_id] = _Participant(
            user_id=user_id,
            username=username,
            device_id=device_id,
            joined_at_ms=t,
        )
        room.updated_at_ms = t
        return room.to_out(), room.user_ids()

    def leave(self, code: str, *, device_id: str) -> tuple[JamRoomOut | None, set[int]]:
        self._prune()
        key = code.strip().upper()
        room = self._rooms.get(key)
        if room is None:
            return None, set()
        affected = room.user_ids()
        room.participants.pop(device_id, None)
        if not room.participants:
            del self._rooms[key]
            return None, affected
        if room.host_device_id == device_id:
            next_host = min(room.participants.values(), key=lambda p: p.joined_at_ms)
            room.host_user_id = next_host.user_id
            room.host_device_id = next_host.device_id
            room.host_name = next_host.username
        room.updated_at_ms = now_ms()
        return room.to_out(), affected | room.user_ids()

    def leave_all_for_device(self, device_id: str) -> list[tuple[str, JamRoomOut | None, set[int]]]:
        results: list[tuple[str, JamRoomOut | None, set[int]]] = []
        for code, room in list(self._rooms.items()):
            if device_id in room.participants:
                out, users = self.leave(code, device_id=device_id)
                results.append((code, out, users))
        return results

    def sync(
        self,
        code: str,
        *,
        device_id: str,
        anchor: JamAnchor,
    ) -> tuple[JamRoomOut, set[int]] | None:
        self._prune()
        room = self._rooms.get(code.strip().upper())
        if room is None:
            return None
        if room.host_device_id != device_id:
            raise PermissionError("Только хост управляет синхронизацией Джема")
        t = now_ms()
        room.anchor = anchor.model_copy(update={"server_time_ms": t})
        room.updated_at_ms = t
        return room.to_out(), room.user_ids()

    def append_track(
        self,
        code: str,
        *,
        device_id: str,
        track: JamTrack,
    ) -> tuple[JamRoomOut, set[int]] | None:
        self._prune()
        room = self._rooms.get(code.strip().upper())
        if room is None:
            return None
        if device_id not in room.participants:
            raise PermissionError("Вы не в этой комнате Джема")
        if len(room.anchor.queue) >= MAX_QUEUE_TRACKS:
            raise ValueError("Очередь Джема переполнена")
        t = now_ms()
        queue = [*room.anchor.queue, track]
        room.anchor = room.anchor.model_copy(update={"queue": queue, "server_time_ms": t})
        room.updated_at_ms = t
        return room.to_out(), room.user_ids()

    def clear(self) -> None:
        self._rooms.clear()


jam_manager = JamManager()
