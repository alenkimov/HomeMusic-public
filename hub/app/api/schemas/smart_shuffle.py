"""Smart shuffle: the next track of a playlist played in an order of its own."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from app.api.schemas.listening import PlayEventsOut
from app.api.schemas.wave import WaveTrackOut
from app.play_events import ORIGIN_PATTERN
from app.schema import Schema


class SmartStartIn(Schema):
    context: str = Field(max_length=80, pattern=r"^(liked|playlist:\S{1,64})$")  # "liked" or "playlist:<Navidrome id>"
    # the context's songs in its order (a playlist: new ones at the end; «Любимое»: the newest first): a
    # Navidrome song id, or a catalog ref (has a colon) for a ♥ not downloaded yet
    # as many as a list has: «Любимое» of years of likes is thousands (5305 here, where 5000 said «недоступно»)
    songs: list[str] = Field(min_length=1, max_length=50_000)
    current: str | None = Field(default=None, max_length=80)  # the song tapped or playing now: it plays first
    title: str | None = Field(default=None, max_length=256)  # the playlist's name, kept for the analytics
    origin: str | None = Field(default=None, max_length=32, pattern=ORIGIN_PATTERN)
    client: str | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def _ids(self) -> SmartStartIn:
        if any(not s or len(s) > 80 for s in self.songs):
            raise ValueError("songs: ids up to 80 characters")
        return self


class SmartNextIn(Schema):
    played: list[Any] = Field(default_factory=list, max_length=500)  # the events since the last call
    at: str | None = Field(default=None, max_length=80)  # the own song the player is at (or passed last)


class SmartTrackIn(Schema):
    ref: str | None = Field(default=None, max_length=64)
    nd_song_id: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _names_one(self) -> SmartTrackIn:
        if not (self.ref or self.nd_song_id):
            raise ValueError("ref or nd_song_id is required")
        return self


class SmartRecOut(WaveTrackOut):
    """A recommendation: the wave's track plus where it goes — right after the own song `after` (an id from
    `own`); `slot` is its number among the recommendations of the list. `sim` — closeness to the context by sound."""

    after: str
    slot: int


class SmartOut(Schema):
    session_id: str
    context: str
    title: str | None = None
    own: list[str] = []  # the own songs in the order to play (start only)
    recs: list[SmartRecOut] = []
    pending: bool = False  # sources still answer: ask again (`next`) in a few seconds for the missing ones
    own_per_rec: int = 3
    recorded: PlayEventsOut | None = None  # what became of `played` (next only)


class SmartAddOut(Schema):
    ok: bool = True
    # added — put in the playlist; downloading — not in the library yet, it is downloaded and put in the playlist
    # after; liked — «Любимое»: the Hub only noted it, the client likes the track itself
    status: Literal["added", "downloading", "liked"]
    playlist_id: str | None = None
