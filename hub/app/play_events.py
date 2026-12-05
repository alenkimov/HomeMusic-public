"""What the player tells the Hub: an event of listening (`PlayEventIn`), when it was (`event_time`: a client's clock
is not trusted blindly) and what a ♥ is put on (`FavoriteTarget`) — read by `app.plays`, `app.favorites` and the
transfers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.models import (
    utcnow,
)
from app.schema import Schema


class FavoriteTarget(Schema):
    target_type: Literal["track", "album", "artist"] = "track"
    # a track: the Hub's id of it, if the Hub knows it — then nothing else need be said; else its catalog ref.
    # `nd_song_id` is how an app that talks to Navidrome names it
    track_id: int | None = Field(default=None, ge=1)
    ref: str | None = Field(default=None, min_length=1, max_length=64)
    nd_song_id: str | None = Field(default=None, min_length=1, max_length=64)
    nd_album_id: str | None = Field(default=None, min_length=1, max_length=64)
    nd_artist_id: str | None = Field(default=None, min_length=1, max_length=64)
    target_data: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _names_target(self):
        import json

        ids = {"track": self.nd_song_id, "album": self.nd_album_id, "artist": self.nd_artist_id}
        named = self.ref or ids[self.target_type] or (self.target_type == "track" and self.track_id)
        if not named or any(v for k, v in ids.items() if k != self.target_type) or \
                (self.track_id and self.target_type != "track"):
            raise ValueError("track_id, ref or matching nd_song_id/nd_album_id/nd_artist_id is required; identifiers must name exactly one target type")
        if self.target_data is not None and len(json.dumps(self.target_data, ensure_ascii=False)) > 8192:
            raise ValueError("target_data exceeds 8192 characters")
        return self


PlayKind = Literal["start", "progress", "interrupted", "error", "skip", "finish", "like", "unlike", "dislike", "undislike"]


# where in the interface a wave or a list was launched: a code, unknown ones are kept as sent
ORIGIN_PATTERN = r"^[a-z][a-z0-9_]*$"


class ListeningArtist(BaseModel):
    name: str = Field(min_length=1, max_length=512)
    ref: str | None = Field(default=None, max_length=64)
    nd_artist_id: str | None = Field(default=None, max_length=64)


class ListeningMetadata(BaseModel):
    title: str | None = Field(default=None, max_length=512)
    album: str | None = Field(default=None, max_length=512)
    artist_credit: str | None = Field(default=None, max_length=512)
    primary_nd_artist_id: str | None = Field(default=None, max_length=64)
    artists: list[ListeningArtist] | None = Field(default=None, max_length=30)
    duration_s: float | None = Field(default=None, ge=0, le=86400)
    isrc: str | None = Field(default=None, max_length=16)
    year: int | None = Field(default=None, ge=1000, le=9999)
    genre: str | None = Field(default=None, max_length=128)


class PlayEventIn(FavoriteTarget):
    """One event of a player. `finish`: the track played to its end, or the user left it after ≥ 90 % of it; `skip`:
    left earlier (next, another track); pause and seeking are no events. `position_s`/`duration_s`: where the player
    was (for `skip`/`finish`). Favorite actions can also name an album or artist through FavoriteTarget."""

    event_id: str = Field(min_length=1, max_length=64)
    ts: datetime
    kind: PlayKind
    ref: str | None = Field(default=None, max_length=64)
    nd_song_id: str | None = Field(default=None, max_length=64)
    playback_id: str | None = Field(default=None, min_length=1, max_length=64)
    device_id: str | None = Field(default=None, min_length=1, max_length=64)
    queue_entry_id: int | None = Field(default=None, ge=1, le=2**53 - 1)
    queue_claim: str | None = Field(default=None, min_length=1, max_length=64)
    listened_ms: int | None = Field(default=None, ge=0, le=604800000)
    track_metadata: ListeningMetadata | None = None
    position_s: float | None = Field(default=None, ge=0, le=86400)
    duration_s: float | None = Field(default=None, ge=0, le=86400)
    context: str | None = Field(default=None, max_length=128)
    page: str | None = Field(default=None, max_length=128)  # the page the list was started on ("/playlist/12")
    client: str = Field(min_length=1, max_length=32)
    reverts_event_id: str | None = Field(default=None, min_length=1, max_length=64)
    # analytics only (the taste profile never reads them): one id for every event of a launched list ("wave:<sid>"
    # for a wave) and where it was launched (`mix_page`, `album`...)
    launch_id: str | None = Field(default=None, min_length=1, max_length=64)
    launch_origin: str | None = Field(default=None, max_length=32, pattern=ORIGIN_PATTERN)

    @model_validator(mode="after")
    def _names_a_track(self) -> PlayEventIn:
        playback_kinds = ("start", "progress", "interrupted", "error", "skip", "finish")
        if self.target_type != "track" and self.kind in playback_kinds:
            raise ValueError("playback events require a track")
        if (self.playback_id is None) != (self.device_id is None):
            raise ValueError("playback_id and device_id must be provided together")
        if (self.queue_entry_id is None) != (self.queue_claim is None) or (self.queue_claim and self.kind != "start"):
            raise ValueError("a manual queue claim requires a playback start and its entry ID")
        if self.kind in ("progress", "interrupted", "error") and (not self.playback_id or self.listened_ms is None):
            raise ValueError("checkpoint requires playback_id, device_id and listened_ms")
        if self.listened_ms is not None and (self.kind not in playback_kinds or not self.playback_id):
            raise ValueError("listened_ms requires a playback attempt")
        if self.track_metadata is not None and (self.target_type != "track" or self.kind not in playback_kinds):
            raise ValueError("track_metadata requires a playback event")
        if self.target_type == "album" and self.kind in ("dislike", "undislike"):
            raise ValueError("dislikes support tracks and artists")
        if self.reverts_event_id and (self.kind not in ("like", "unlike") or self.reverts_event_id == self.event_id):
            raise ValueError("only another favorite decision can be reverted")
        return self


MAX_FUTURE = timedelta(hours=1)  # a client clock this far ahead is wrong: the event gets the time it came in


def event_time(ts: datetime, now: datetime | None = None) -> datetime:
    """UTC without tzinfo; an obviously wrong clock is corrected, with a three-calendar-year intake window."""
    now = now or utcnow()
    if ts.tzinfo is not None:
        ts = ts.astimezone(UTC).replace(tzinfo=None)
    try:
        cutoff = now.replace(year=now.year - 3)
    except ValueError:  # February 29 in a non-leap target year
        cutoff = now.replace(year=now.year - 3, day=28)
    return now if ts > now + MAX_FUTURE or ts < cutoff else ts
