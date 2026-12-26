"""Listening: plays and dislikes as the apps report them, and the mixes made of them."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import Field, SerializeAsAny, model_validator

from app.catalog.models import CatalogArtist
from app.catalog.schemas import TrackOut
from app.schema import Schema


class PlayEventsIn(Schema):
    # validated one by one (`PlayEventIn`): a malformed event is rejected alone
    events: list[Any] = Field(max_length=500)
    expected_user_id: int | None = None


class PlayEventRejected(Schema):
    index: int
    event_id: str | None = None
    detail: str


class PlayEventsOut(Schema):
    accepted: int
    duplicates: int  # event_id already stored: sent before
    rejected: list[PlayEventRejected] = []


class DislikeIn(Schema):
    """«Не нравится»: a track (`ref` and/or `nd_song_id`) or an artist (`artist_ref`, catalog). `artist`/`title`
    are for showing the list."""

    track_id: int | None = Field(default=None, ge=1)  # the Hub's track, if the Hub knows it
    ref: str | None = Field(default=None, max_length=64)
    nd_song_id: str | None = Field(default=None, max_length=64)
    artist_ref: str | None = Field(default=None, max_length=64)
    artist: str | None = Field(default=None, max_length=512)
    title: str | None = Field(default=None, max_length=512)
    context: str | None = Field(default=None, max_length=128)
    client: str = Field(default="pwa", min_length=1, max_length=32)

    @model_validator(mode="after")
    def _one_target(self) -> DislikeIn:
        track = bool(self.track_id or self.ref or self.nd_song_id)
        if track == bool(self.artist_ref):
            raise ValueError("a track (track_id / ref / nd_song_id) or an artist (artist_ref)")
        return self


class DislikeOut(Schema):
    id: int
    track_id: int | None = None  # the Hub's track, if the Hub knows the song
    ref: str | None = None
    nd_song_id: str | None = None
    artist_ref: str | None = None
    artist: str | None = None
    title: str | None = None
    source: str  # app/pwa/yandex_import
    created_at: datetime
    # of an artist's mark: everything the artist is known by — every record a catalog keeps of them (`artist_ref`
    # among them) and every spelling of the name. The mark is of all of it
    artist_refs: list[str] = []
    artist_names: list[str] = []


MixMode = Literal["normal", "favorites", "discover", "popular"]


class MixTrackOut(TrackOut):
    """A song of a mix: the catalog track (`ref` "dz:…"; a song only the library has — `source` "nd", `ref`
    "nd:<song>") with the library state, and why it is in the mix."""

    position: int
    generator: str  # the strongest of the generators that gave it: favorites/stash/ytm_radio/...
    generator_title: str  # for showing: «Любимое», «Похожее: радио YouTube Music»...
    generators: list[str] = []  # all of them
    familiar: bool  # familiar to the user (their history or a well-known artist) or new
    score: float
    sim: float | None = None  # closeness to the taste by sound (the embedder), None — not known


class MixGeneratorRunOut(Schema):
    """How a generator of the mix did: what it found, how much of it went in, how long it took."""

    tracks: int
    used: int
    seconds: float | None = None
    error: str | None = None
    off: bool = False  # turned off: not asked


class MixOut(Schema):
    id: int
    title: str
    description: str
    mode: MixMode
    mode_title: str
    created_at: datetime
    nd_playlist_id: str | None = None  # the Navidrome playlist «Микс дня» (the same id every day)
    ready: int  # songs in the library already (in the playlist)
    total: int
    tracks: list[MixTrackOut] = []
    generators: dict[str, MixGeneratorRunOut] = {}


class ArtistRefOut(Schema):
    """An artist picked on «Что вы слушаете?»: the catalog's page and the name."""

    ref: str
    name: str


class MixSettingsOut(Schema):
    mode: MixMode
    mix_hour: int
    timezone: str
    next_build_at: datetime  # local time
    nd_playlist_id: str | None = None
    artists: list[ArtistRefOut] = []  # picked on «Что вы слушаете?»


class MixTodayOut(Schema):
    mix: MixOut | None = None  # None: not built yet (no history and no picked artists, or the first build is on)
    building: bool = False  # a build is queued or running
    settings: MixSettingsOut
    onboarding: bool = False  # a new user without history and picked artists: show «Что вы слушаете?»


class ForYouItem(Schema):
    """A list of «Для вас» (`/api/for-you`): "mix", "weekly" or a kind of the lists of a rule."""

    kind: str
    title: str
    count: int | None = None  # tracks it has now; None: nothing was made yet
    fresh: bool = False  # a mix or an issue made since the user last opened the list


class ForYouMixOut(Schema):
    """«Микс дня» on its page: the mix shown, whether it is today's, whether one is being made."""

    id: int | None
    current: bool
    building: bool
    settings: MixSettingsOut
    onboarding: bool  # no history, no picked artists and no mix: «Что вы слушаете?»


class WeeklyIssueOut(Schema):
    id: int
    week: date
    count: int


class ForYouWeeklyOut(Schema):
    """«Открытия недели» on its page: the issue shown, and every issue to go back to."""

    issue: int | None
    week: date | None
    latest: bool
    building: bool
    issues: list[WeeklyIssueOut]


class ForYouOut(Schema):
    """A list of «Для вас» as its page shows it: the tracks (`TrackOut`s of the list's own kind), and what is the
    list's own beside them."""

    kind: str
    title: str
    context: str  # the player's context of a list started from here
    tracks: list[SerializeAsAny[TrackOut]] = []  # each with what its kind adds (a mix's place, a playlist's date…)
    note: str | None = None  # one more thing to say under the name: «скачано 32», «прежний микс»
    refresh_s: int | None = None  # the list is being made: ask again this soon
    plays: dict[str, int] | None = None  # a top: Navidrome song id -> the listens its rule counted
    plays_label: str | None = None
    mix: ForYouMixOut | None = None
    weekly: ForYouWeeklyOut | None = None


class MixSettingsIn(Schema):
    mode: MixMode | None = None
    mix_hour: int | None = Field(default=None, ge=0, le=23)


class MixRebuildIn(Schema):
    user_id: int | None = None  # admin: another user's mix; default — one's own


class TasteOnboardingOut(Schema):
    needed: bool  # no history and no picked artists: the mix can't be made yet
    selected: list[ArtistRefOut] = []
    suggestions: list[CatalogArtist] = []
    # what `suggestions` are: those this server listens to, the catalog's chart (a server without music), the search
    source: Literal["server", "chart", "search"] = "server"


class ArtistNearOut(Schema):
    artist: CatalogArtist
    match: float  # 0…1, how near Last.fm holds them to be


class ArtistMapOut(Schema):
    """«Карта»: an artist and those around them, nearest first."""

    center: CatalogArtist
    around: list[ArtistNearOut] = []
    more: bool = False  # asking for more (`n`) may give more


class TasteArtistsIn(Schema):
    artist_refs: list[str] = Field(min_length=1, max_length=300)
