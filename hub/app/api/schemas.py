"""Request/response models of the Hub HTTP API (the contract of the web app)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, SerializeAsAny, StringConstraints, model_validator

from app.catalog.models import CatalogAlbum, CatalogArtist, CatalogPlaylist, CatalogTrack
from app.models import FileEventKind, RecentKind
from app.providers.base import Candidate
from app.schema import Schema

# --- answers of an action ------------------------------------------------------------


class OkOut(Schema):
    """An action done: nothing more to say of it."""

    ok: bool = True


class CountOut(Schema):
    count: int  # how many it took


class RemovedOut(Schema):
    removed: int  # how many went


class QueuedOut(Schema):
    queued: int  # how many were put in line


# --- auth ------------------------------------------------------------------------------


ImportSource = Literal["yandex", "spotify", "vk"]  # a service music is transferred from


class SearchRecentIn(Schema):
    """A line of «Недавнее»: a query asked for (`kind` "query", `title` is the query), or a result that was opened."""

    kind: RecentKind = "query"
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
    subtitle: Annotated[str, StringConstraints(strip_whitespace=True, max_length=512)] | None = None
    ref: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)] | None = None
    cover_url: Annotated[str, StringConstraints(max_length=1024)] | None = None
    link: Annotated[str, StringConstraints(max_length=512, pattern=r"^/")] | None = None

    @model_validator(mode="after")
    def _whole(self) -> SearchRecentIn:
        if self.kind == "query":
            if len(self.title) < 2:
                raise ValueError("a query is two characters at least")
            self.subtitle = self.ref = self.cover_url = self.link = None
        elif not self.ref:
            raise ValueError("what was opened is known by its ref")
        return self


class SearchRecentOut(Schema):
    key: str
    kind: RecentKind
    title: str
    subtitle: str | None = None
    ref: str | None = None
    cover_url: str | None = None
    link: str | None = None


class SearchHistoryOut(Schema):
    items: list[SearchRecentOut]


class LoginIn(Schema):
    username: str
    password: str


class MeOut(Schema):
    id: int
    username: str
    is_admin: bool
    public_music_url: str = ""
    public_hub_url: str = ""  # for links that leave the Hub (an invite: where to open it)
    email: str | None = None  # the email the account registered with (sign-in by it, too)
    # the server has a Last.fm key: «Карта» of artists is there (it is Last.fm's word of who is near whom)
    artist_map: bool = False


class AuthOptionsOut(Schema):
    """What the sign-in screen offers: registration by invite code, by email (a code in a letter, no invite)."""

    invites: bool = True
    email_signup: bool = False
    # the public address of the Navidrome these accounts are for
    music_url: str = ""


class RegisterIn(Schema):
    code: str
    username: str
    password: str


class EmailCodeIn(Schema):
    email: str = Field(max_length=320)


class EmailCodeOut(Schema):
    resend_in: int  # seconds before another letter may be asked for


class EmailRegisterIn(Schema):
    email: str = Field(max_length=320)
    code: str = Field(max_length=16)
    username: str
    password: str


# --- admin -------------------------------------------------------------------------------

class InviteIn(Schema):
    note: str = Field("", max_length=128)
    days: int | None = Field(None, ge=1, le=90)  # default INVITE_DAYS


class InviteOut(Schema):
    id: int
    code: str  # formatted «ABCD-EFGH»
    note: str
    status: Literal["active", "used", "expired"]
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None = None
    used_by: str | None = None  # username


class AdminUserOut(Schema):
    """A Navidrome user with what the Hub knows about them. `id` is null for users who never opened the Hub."""

    id: int | None = None
    username: str
    name: str = ""
    is_admin: bool = False
    in_hub: bool = True
    created_at: datetime | None = None
    last_seen_at: datetime | None = None  # last request to the Hub
    player_seen_at: datetime | None = None  # Navidrome's lastAccessAt (the player, any client)
    email: str | None = None  # registered by email
    invite_note: str | None = None
    ai_cost_usd: float = 0
    ai_cost_30d_usd: float = 0
    ai_requests: int = 0
    ai_last_at: datetime | None = None
    downloads_done: int = 0
    downloads_failed: int = 0
    downloads_active: int = 0
    tracks_added: int = 0  # library tracks this user brought in (downloads and own files)
    uploads: int = 0
    starred_songs: int | None = None  # ♥, from Navidrome; null if it did not answer
    playlists: int | None = None


class AdminUsersOut(Schema):
    users: list[AdminUserOut]
    ai_cost_usd: float = 0
    ai_cost_30d_usd: float = 0
    library_tracks: int = 0


class AiUsageOut(Schema):
    kind: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    created_at: datetime


class AiMonthOut(Schema):
    month: str  # "2026-10"
    cost_usd: float
    requests: int


class AdminDownloadOut(Schema):
    artist: str
    title: str
    track_id: int | None = None
    track_ref: str | None = None
    status: str
    created_at: datetime


class AdminUserDetailOut(AdminUserOut):
    ai_months: list[AiMonthOut] = []
    ai_recent: list[AiUsageOut] = []
    recent_downloads: list[AdminDownloadOut] = []


# --- library -----------------------------------------------------------------------------


class LibTrackOut(Schema):
    id: int
    nd_song_id: str | None
    album_id: int | None
    artist: str
    title: str
    album: str | None
    album_artist: str | None
    track_no: int | None
    disc_no: int | None
    year: int | None
    duration_s: int | None
    bitrate_kbps: int | None
    codec: str | None
    explicit: bool | None
    source: str | None
    locked: bool
    warnings: list[str] = []
    path: str
    # a search found it by these — its other names, its artists' other spellings — not by what the row shows
    found_by: list[str] = []
    versions: int = 0  # how many recordings the song it is has here (0: it is nobody's version)


class TrackSourceOut(Schema):
    """Where a library file came from: `source` is the provider (hitmoz/hitmos_fm/ytdlp) or upload/manual."""
    source: str | None
    source_url: str | None
    acquired_at: datetime


class LibAlbumOut(Schema):
    id: int
    uid: str
    title: str
    album_artist: str
    year: int | None
    release_type: str | None
    genre: str | None
    deezer_album_id: str | None
    track_count: int = 0
    has_cover: bool = False
    cover_url: str | None = None
    # the album itself (its name, its picture, merging) can be changed by who asks: all of its tracks are theirs
    can_edit: bool = True
    nd_album_id: str | None = None
    tracks: list[LibTrackOut] | None = None


class AlbumPatchIn(Schema):
    title: str | None = None
    album_artist: str | None = None
    year: int | None = None
    genre: str | None = None
    release_type: Literal["album", "single", "ep", "compilation"] | None = None


class AlbumCreateIn(Schema):
    title: str
    album_artist: str
    year: int | None = None
    genre: str | None = None
    release_type: Literal["album", "single", "ep", "compilation"] | None = "album"


class AlbumMergeIn(Schema):
    source_ids: list[int]
    target_id: int
    # what comes out («Объединение альбомов»): its name, its artist, the part whose picture it takes; none: the target's
    title: str | None = Field(default=None, max_length=512)
    album_artist: str | None = Field(default=None, max_length=512)
    cover_from: int | None = None


class AlbumEditionIn(Schema):
    source_ref: str = Field(min_length=1, max_length=128)


class AlbumEditionTrackOut(Schema):
    title: str
    duration_s: int | None = None
    disc_no: int | None = None
    track_no: int | None = None
    additional: bool = False


class AlbumEditionOut(Schema):
    release_id: int
    title: str
    artist: str
    year: int | None = None
    release_date: date | None = None
    record_type: str | None = None
    attached: bool = False
    cover_url: str | None = None
    track_count: int | None = None
    sources: list[str]
    links: list[ServiceLinkOut]
    tracks: list[AlbumEditionTrackOut]


class TracksDeleteIn(Schema):
    """The files of several tracks, deleted together. `dry`: nothing is deleted — only what would be is counted."""

    track_ids: list[int] = Field(min_length=1, max_length=20000)
    dry: bool = False


class TracksDeleteOut(Schema):
    deleted: int  # the tracks whose files went to the trash (`dry`: would go)
    kept: int  # left alone: somebody else keeps them, and the asker is no admin
    others: int  # of the deleted, the ones other listeners kept (an admin's deletion takes them out of their lists)
    mine: int  # of the deleted, the ones in the asker's own playlists or «Любимое»


class TracksMoveIn(Schema):
    track_ids: list[int]
    album_id: int


class TrackAlbumIn(Schema):
    album_id: int | None = Field(gt=0)
    release_id: int | None = Field(default=None, gt=0)


class TrackAlbumOut(Schema):
    album_id: int | None
    title: str | None
    can_change: bool


class TrackAlbumChoice(Schema):
    album_id: int | None = None
    release_id: int | None = None
    title: str
    artist: str
    year: int | None = None
    cover_url: str | None = None
    cover_match: bool = False
    in_tracklist: bool = False


class VersionOut(Schema):
    """A recording of a song (app/library/versions.py): a track of its own, and what it is among the others."""

    track_id: int
    title: str
    artist: str
    album: str | None = None
    duration_s: int | None = None
    label: str | None = None  # what it is, in a word: «старая версия», «Deluxe»
    preferred: bool = False
    catalog_link: bool = False
    cover_url: str | None = None
    ref: str | None = None
    verified_audio_ref: str | None = None
    nd_song_id: str | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    has_file: bool = False


class VersionLabelOut(Schema):
    track_id: int
    ref: str | None = None
    nd_song_ids: list[str]
    source_urls: list[str]
    label: str


class VersionsOut(Schema):
    """The song a track is: every version of it, the preferred one first (one alone: the track is nobody's version)."""

    track_id: int
    song_id: int | None = None
    title: str
    versions: list[VersionOut] = []


class AlternateNameOut(Schema):
    id: int | None = None
    name: str
    source: str  # renamed / file / manual / catalog


class TrackEditOut(Schema):
    """What the window of a track's names shows (app/library/edits.py)."""

    track_id: int
    title: str
    artist: str
    # what the catalog calls it (None: the catalog does not know the song): what «вернуть» goes back to
    catalog_title: str | None = None
    catalog_artist: str | None = None
    renamed: bool = False
    # a song of a catalog: its artists are the catalog's (renamed as an artist, on their page); else they are
    # changed in «Исполнители»
    from_catalog: bool = False
    last_by: str | None = None
    last_at: datetime | None = None
    own_cover: bool = False
    cover_url: str | None = None
    album_id: int | None = None  # its album of the library, whose cover can be changed too
    album_title: str | None = None
    has_file: bool = False
    producer: str | None = None  # who made the beat, where the track's name said so
    # the other names it is known by (`id` None: the catalog's, which is not kept here and cannot be dropped)
    names: list[AlternateNameOut] = []


class AlbumEditOut(Schema):
    album_id: int | None = None
    title: str
    album_artist: str
    names: list[AlternateNameOut] = []
    can_edit: bool = True
    # a release of a catalog: its names are the catalog's — one of them is shown, more may be added; its artists are
    # the catalog's. Else every name is the person's to put right, and its artists are changed in «Исполнители»
    from_catalog: bool = False


class ArtistPickIn(Schema):
    """An artist picked in a form: one the Hub has (`id`), or a name (the artist of that spelling, or a new one)."""
    id: int | None = None
    name: str = Field("", max_length=300)


class ArtistShownOut(Schema):
    id: int
    name: str


class AlbumArtistsOut(Schema):
    album_id: int
    title: str
    artists: list[ArtistShownOut]
    tracks: int  # of its tracks, those by the album's artists: they follow when «И у треков альбома»


class AlbumArtistsIn(Schema):
    artists: list[ArtistPickIn] = Field(min_length=1, max_length=20)
    tracks: bool = True


class TrackArtistsOut(Schema):
    track_id: int
    title: str
    album_title: str | None = None
    artists: list[ArtistShownOut]
    feat: list[ArtistShownOut]  # the guests: after «feat.» in its line
    fixed: list[int] = []  # a song of a catalog: the catalog's artists — kept, first; others may be added


class TrackArtistsIn(Schema):
    artists: list[ArtistPickIn] = Field(min_length=1, max_length=20)
    feat: list[ArtistPickIn] = Field(default=[], max_length=20)


class AlbumNameIn(Schema):
    name: str = Field(min_length=1, max_length=512)


class AlbumRenameIn(Schema):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
    album_artist: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)] | None = None


class TrackPatchIn(Schema):
    title: str | None = None
    artist: str | None = None
    track_no: int | None = None
    disc_no: int | None = None
    genre: str | None = None
    explicit: bool | None = None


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


class StarIn(Schema):
    song_ids: list[str] = []
    album_ids: list[str] = []
    artist_ids: list[str] = []
    # catalog refs: owned tracks/albums are resolved to Navidrome ids
    catalog_album_ref: str | None = None
    # catalog tracks liked by an import and not downloaded yet (`StarredOut.refs`): only unstar applies
    refs: list[str] = []
    unstar: bool = False
    targets: list[FavoriteTarget] = Field(default_factory=list, max_length=500)
    event_id: str | None = Field(default=None, min_length=1, max_length=64)
    ts: datetime | None = None
    client: str = Field(default="pwa", min_length=1, max_length=32)
    context: str | None = Field(default=None, max_length=128)


class FavoriteSubjectOut(Schema):
    """A ♥ as the Hub keeps it: what it is of, every name it is known by, and whose it is — the listener's own, or one
    an import brought that the library holds."""

    target_type: Literal["track", "album", "artist"]
    key: str
    ref: str | None = None
    nd_id: str | None = None
    liked: bool
    liked_since: datetime | None = None
    event_id: str | None = None
    aliases: list[str]
    target_data: dict[str, Any] | None = None  # what the client said of it when it liked it, kept as it came
    provenance: Literal["own", "import"]


class StarredOut(Schema):
    """The current user's Navidrome stars (♥ in the Hub and the app's «Любимое»)."""

    song_ids: list[str] = []
    album_ids: list[str] = []
    artist_ids: list[str] = []
    subjects: list[FavoriteSubjectOut] = []
    # catalog tracks the user liked in another service (an import) that are not in the library yet
    refs: list[str] = []


# --- catalog (with library ownership) ---------------------------------------------------

OwnedStatus = Literal["full", "partial", "none"]


class FileOut(Schema):
    """The file a track of the library plays from, as a list and the player say it: where it came from (a provider;
    "upload"), what it is (mp3, flac, opus…), its bitrate, and what it sounds like when that is less than it says
    (`library.probe.sounds_like`)."""

    source: str | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    sounds_like_kbps: int | None = None
    uid: str | None = None  # which file it is: a file put in its place (another one picked, an upgrade) has another


class TrackFileOut(FileOut):
    """A file of a track in the library (`library.files`): the main one plays, the others are kept beside it."""

    id: int
    main: bool = False
    name: str  # the file's name in the library
    acquired_at: datetime
    source_url: str | None = None
    download_id: int | None = None  # the download that brought it, when it kept its journal (`steps`)


class FileEventOut(Schema):
    """A line of the journal of a track's files: `kind` added / main / trashed / restored / lost; `why` download /
    upload / picked / upgrade / listener / revert / missing."""

    id: int
    kind: FileEventKind
    why: str
    at: datetime
    who: str | None = None
    file: FileOut
    name: str | None = None
    file_id: int | None = None  # the file, while the track has it
    can_restore: bool = False  # «trashed»: the trash folder keeps it still


class TrackFilesOut(Schema):
    """A track's files (`/file/<track>`): the files it has, the main one first, and their journal, the latest
    first."""

    track_id: int
    artist: str
    title: str
    files: list[TrackFileOut] = []
    events: list[FileEventOut] = []
    trash_days: int


class StepCandidateOut(Schema):
    """The file a line of a download's journal is about."""

    artist: str
    title: str
    provider: str
    bitrate_kbps: int | None = None
    duration_s: int | None = None
    page_url: str


class DownloadStepOut(Schema):
    """A line of a download's journal (`jobs.downloads.step`): what happened, and the file it is about."""

    t: str  # ISO time, as written
    kind: Literal["info", "ok", "warn", "bad"]
    text: str
    failed_provider: str | None = None
    cand: StepCandidateOut | None = None


class DownloadStepsOut(Schema):
    """How a file came: the journal of the download that brought it."""

    steps: list[DownloadStepOut] = []
    download_id: int | None = None  # the download itself, when it is the asker's own (its page has more: the files found)


class TrackOut(CatalogTrack):
    owned: bool = False
    versions: int = 0  # how many recordings the song it is has here, itself among them (0: it is nobody's version)
    file: FileOut | None = None  # an owned track: its file
    library_track_id: int | None = None
    release_id: int | None = None
    hub_artist_id: int | None = None
    hub_artist_ids: list[int | None] = []
    nd_song_id: str | None = None
    downloading: bool = False  # a download of it is under way (not counting the Hub's own quiet ones)
    # known by its name alone: no file and no record of the catalog — nothing to play until it is given a file
    unknown: bool = False
    unavailable: bool = False  # a catalog track whose latest completed search yielded no playable recording
    # in a list: when the track was added to it (a playlist, the likes); else when it came into the library
    added_at: datetime | None = None


class ServiceLinkOut(Schema):
    """A page of a music service: the release there."""

    service: str  # deezer / yandex
    url: str


class AlbumOut(CatalogAlbum):
    catalog_unlisted: bool = False
    edition_count: int = 1
    owned_status: OwnedStatus = "none"
    library_album_id: int | None = None
    release_id: int | None = None
    hub_artist_id: int | None = None
    hub_artist_ids: list[int | None] = []
    owned_count: int = 0
    tracks: list[TrackOut] | None = None  # type: ignore[assignment]
    # where the release can be opened: its own catalog, and another that has the same release (its own page only)
    links: list[ServiceLinkOut] = []
    found_in: list[str] = []  # catalogs whose records were combined into this search or discography result


class ArtistSourceOut(Schema):
    """A place an artist is known in, as that place shows them: a record of a catalog (one artist may have several)."""

    service: str  # deezer / catalog
    ref: str | None = None  # the catalog's record
    name: str  # what they are called there
    picture_url: str | None = None
    followers: int | None = None
    listeners: int | None = None
    monthly_listeners: int | None = None
    releases: int | None = None
    url: str | None = None  # their page there


class ArtistPageOut(Schema):
    artist: CatalogArtist
    top_tracks: list[TrackOut] = []
    albums: list[AlbumOut] = []
    singles: list[AlbumOut] = []
    compilations: list[AlbumOut] = []
    excluded: int = 0  # releases said to be a namesake's: not among these
    banner_url: str | None = None  # the wide picture over the page (None: there is none — the round photo then)
    top_track_sources: list[str] = []  # the ranking source for each displayed track, in list order
    # the catalog's records the page is drawn of — one artist may have several
    profiles: list[str] = []
    sources: list[ArtistSourceOut] = []  # each of them, and Last.fm, as they show the artist


class NamesakeIn(Schema):
    """Releases of an artist of the catalog that are a namesake's («это другой TAK»), or — to bring back — the
    ones that are theirs after all (`album_refs` None: everything excluded of the artist)."""

    artist_ref: str = Field(min_length=3, max_length=64)
    album_refs: list[str] | None = Field(default=None, max_length=500)


class NamesakeOut(Schema):
    artist_ref: str
    artist: str
    album_ref: str
    title: str
    record_type: str | None = None
    year: int | None = None
    cover_url: str | None = None


class DiscographyOut(Schema):
    """Everything an artist released, newest first, each release with its tracks: the page shows it by releases and
    searches all of it at once."""

    artist: CatalogArtist
    albums: list[AlbumOut] = []
    excluded: int = 0  # releases said to be a namesake's: not among `albums`
    profiles: list[str] = []  # as `ArtistPageOut.profiles`
    spotify_partial: bool = False
    spotify_pending: bool = False
    refreshing: bool = False
    observed_at: datetime | None = None


class SearchArtistOut(CatalogArtist):
    found_in: list[str] = []
    # kept out of the artists shown (after them, for «Показать скрытые»): hidden — by hand; empty — a page with no music
    hidden: Literal["hidden", "empty"] | None = None


class SearchTrackOut(TrackOut):
    found_in: list[str] = []


class SearchOut(Schema):
    library: list[LibTrackOut] = []
    artists: list[SearchArtistOut] = []
    albums: list[AlbumOut] = []
    tracks: list[SearchTrackOut] = []
    playlists: list[CatalogPlaylist] = []
    tracks_next: int | None = None  # offset of the next page of tracks (GET /api/search/tracks); None — that's all
    errors: list[str] = []  # e.g. "Deezer недоступен"


class CatalogPlaylistOut(Schema):
    playlist: CatalogPlaylist
    tracks: list[TrackOut] = []
    local_tracks: int = 0
    skipped: int = 0


class SearchMineOut(Schema):
    """What a listener keeps, searched: the artists they follow and the tracks of their playlists and «Любимое»."""

    artists: list[CatalogArtist] = []
    tracks: list[TrackOut] = []


class CoverOptionOut(Schema):
    key: str
    title: str
    artist: str
    source: str
    track_id: int | None = None


class CoverSearchOut(Schema):
    covers: list[CoverOptionOut]
    incomplete: bool = False


class SearchTracksOut(Schema):
    """A further page of the catalog track search."""

    tracks: list[SearchTrackOut] = []
    next_offset: int | None = None  # None — the end of the results


class ProviderSearchOut(Schema):
    candidates: list[Candidate] = []
    errors: list[str] = []


# --- downloads -----------------------------------------------------------------------------


class DownloadTrackIn(Schema):
    """A track to download. Either catalog data (artist/title + refs) or a concrete provider candidate."""

    artist: str
    title: str
    album: str | None = None
    duration_s: int | None = None
    isrc: str | None = None
    explicit: bool | None = None
    version: str | None = None
    catalog_ref: str | None = None  # "dz:123" track ref (gives album/tags)
    candidate: Candidate | None = None  # user picked this exact file (provider search)


class DownloadIn(Schema):
    items: list[DownloadTrackIn] = []
    track_refs: list[str] = []
    album_ref: str | None = None
    artist_ref: str | None = None  # whole discography
    record_types: list[str] = ["album", "single", "ep"]  # for artist_ref
    playlist_id: str | None = None
    playlist_ids: list[str] = Field(default_factory=list, max_length=50)  # several playlists at once
    new_playlist_name: str | None = None
    force: bool = False  # re-download even if owned (new file next to the old one)


class ListenOut(Schema):
    """What plays for a catalog track before it is downloaded (GET /api/listen)."""

    ref: str
    kind: Literal["full", "library"]  # the file a download would pick / own file
    artist: str
    title: str
    duration_s: int | None = None
    provider: str | None = None  # hitmoz / hitmos_fm / ytdlp for "full"
    bitrate_kbps: int | None = None
    # the file that plays, as the player says it: where it came from (a provider; "upload"), what it is (mp3, flac,
    # opus…), and what it sounds like when that is less than it says (`library.probe.sounds_like`)
    source: str | None = None
    codec: str | None = None
    sounds_like_kbps: int | None = None
    file_uid: str | None = None  # an own file: which one (`FileOut.uid`)
    audio_ref: str | None = None
    page_url: str | None = None
    nd_song_id: str | None = None  # "library": the Navidrome song (♥, the app's player)
    track_id: int | None = None  # the Hub's track, if the Hub knows the song (tags, playlists)
    stream_url: str  # audio with Range support, same session cookie


class ListenPrefetchIn(Schema):
    """Catalog tracks on the user's screen, top first (POST /api/listen/prefetch); replaces the previous list."""

    refs: list[str] = Field(default_factory=list, max_length=100)


class ListenPrefetchOut(Schema):
    queued: int  # tracks whose file is not picked yet and will be, in this order


class DownloadBatchOut(Schema):
    batch_id: int
    queued: int
    already_owned: int
    playlist_id: str | None = None
    expanding: bool = False  # catalog refs are turned into items by a background job; `queued` doesn't count them


class DownloadItemOut(Schema):
    id: int
    batch_id: int
    status: str
    progress: float
    artist: str
    title: str
    album: str | None = None
    duration_s: int | None = None
    provider: str | None = None
    error: str | None = None
    # what the error is, for the page to tell by: not_found / no_catalog_record / rejected / none_fit; none — other
    error_kind: Literal["not_found", "no_catalog_record", "rejected", "none_fit"] | None = None
    warnings: list[str] = []
    track_id: int | None = None
    attach_to_track_id: int | None = None  # a manually selected file goes into this existing recording
    nd_song_id: str | None = None  # Navidrome song once imported and scanned
    playlist_id: str | None = None  # target Navidrome playlist of the batch
    track_ref: str | None = None  # catalog track the item was made from (dz:…)
    # queued by an import, a mix or the wave, nobody asked to download it: not shown as a download; false once the
    # track is downloaded explicitly too
    quiet: bool = False
    import_id: int | None = None  # queued by this import (`/api/imports`)
    origin: str | None = None  # who queued a quiet one: import / mix / wave / upgrade (`owned.origin`)
    candidates: list[Candidate] | None = None  # only in detail view
    # the journal, only in detail view: the steps in order — {t, kind: info/ok/warn/bad, text, failed_provider?, cand?: the file
    # the step is about ({artist, title, provider, bitrate_kbps, duration_s, page_url})}
    log: list[DownloadStepOut] | None = None
    chosen: Candidate | None = None
    hidden: bool = False  # taken off the list by the user (comes with an event: other open pages drop it too)
    created_at: datetime
    updated_at: datetime


class DownloadGroupOut(Schema):
    """A group of «Загрузки»: a transfer's downloads, a mix's, the wave's, the better files' — or the user's own."""
    key: str  # own / import:<id> / mix / wave / upgrade
    origin: str | None = None
    import_id: int | None = None
    source: ImportSource | None = None  # the transfer's service
    title: str | None = None  # the transfer's collection or account
    import_status: str | None = None
    now: int = 0  # under way
    review: int = 0  # need the user: failed / a file to choose
    done: int = 0  # done or cancelled


class DownloadsOverviewOut(Schema):
    now: int = 0
    review: int = 0
    done: int = 0
    groups: list[DownloadGroupOut] = []


class DownloadGroupIn(Schema):
    group: str = Field(min_length=1, max_length=40)


class DownloadIdsIn(Schema):
    ids: list[int] = Field(min_length=1, max_length=5000)


class RetryIn(Schema):
    candidate_index: int | None = None
    candidate_ref: str | None = Field(default=None, max_length=300)
    url: str | None = None  # hitmoz/hitmos.fm song page or a YouTube link


class DownloadLinkIn(Schema):
    url: str = Field(min_length=1)


# --- uploads -----------------------------------------------------------------------------


class UploadMatch(Schema):
    """The song of the catalog an uploaded file was told to be (`library/recognize.py`)."""

    state: Literal["found", "doubt", "none"]
    why: str | None = None  # of a doubt: what speaks against the record
    by_hand: bool = False  # the listener picked the record
    ref: str | None = None
    title: str | None = None
    artist: str | None = None
    artists: list[str] = []
    album: str | None = None
    album_artist: str | None = None
    album_artists: list[str] = []  # everyone the release is credited to (the main one first)
    album_ref: str | None = None  # the release in the catalog: its page shows what it is
    record_type: str | None = None  # album / single / ep / compile
    year: int | None = None
    duration_s: int | None = None
    cover_url: str | None = None
    track_no: int | None = None


class UploadTwin(Schema):
    """The library's track an uploaded file is of already."""

    track_id: int
    title: str
    artist: str
    album: str | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    by: Literal["sound", "name"]  # how it was told: the same recording by its sound, or the same names and length
    # by the sound: it is the same recording — or only alike (false): a version in another language, a cover over
    # the same music; then the file is another track, and the form only says what it is like
    sure: bool = True
    better: bool = False  # the uploaded file is better than the library's (lossless, or a higher bitrate)


class CoverInfoOut(Schema):
    """A picture inside a file (`library.artwork.cover_info`): the mark of its bytes — one picture in two files is told
    by it —, its size in pixels, its kind and its weight."""

    hash: str
    size: int
    w: int | None = None
    h: int | None = None
    format: str | None = None


class UploadTagsOut(Schema):
    """What an uploaded file's tags say (`library.tagger`), as the upload page reads them."""

    title: str | None = None
    artist: str | None = None
    artists: list[str] = []
    album: str | None = None
    album_artist: str | None = None
    track_no: int | None = None
    disc_no: int | None = None
    year: int | None = None
    genre: str | None = None
    duration_s: float | None = None
    has_cover: bool = False
    cover_info: CoverInfoOut | None = None


class UploadOut(Schema):
    id: int
    orig_name: str
    size: int
    status: str
    tags: UploadTagsOut = UploadTagsOut()
    error: str | None = None
    created_at: datetime
    artists: list[str] = []  # the artists read out of the file's line of them, the main one first
    codec: str | None = None
    bitrate_kbps: int | None = None
    twin: UploadTwin | None = None
    match: UploadMatch | None = None  # what song of the catalog the file is
    weak: bool = False  # the file is heard to be poor (`library/quality.py`)
    # the file's own names, read out of its tags and — where they are empty — its name
    title: str = ""
    artist: str = ""
    single: bool = False  # its «album» is no album: nothing, «Single», the track's own name
    duration_s: float | None = None  # the library has this recording


class UploadTrackIn(Schema):
    """A file to bring into the library. `catalog`: as the song of the catalog it was told to be
    (`UploadOut.match`) — its name, artists and number are the catalog's then, and `title`/`artist` are not read.
    `album_key`: the album of the request it goes into (`UploadCommitIn.albums`) — the album's name, artist, year
    and cover are said there, once for all its files. Without a chosen album or a confirmed catalog release,
    the track is saved on its own."""

    upload_id: int
    catalog: bool = False
    title: str = ""
    artist: str = ""
    album_key: str | None = Field(default=None, max_length=600)
    year: int | None = None
    track_no: int | None = None  # its place in the album (none: the catalog's, else the file's own)
    # the file is another recording of the song the catalog took it for (`UploadOut.match`): it is filed under its own
    # names (`catalog` false) and tied to that record as a version (app/library/versions.py)
    version_of_match: bool = False
    # a record of the catalog that is only like the file is not to be weighed against it by the sound afterwards
    no_check: bool = False
    # another name the song is known by — the one its file had, where the listener keeps it (app/library/artists.py)
    also_title: str | None = Field(default=None, max_length=512)
    # track artwork: the catalog's or the one embedded in the file
    cover: Literal["catalog", "file"] | None = None
    # the library's track this file takes the place of the file of (the upload is the better one): it becomes
    # that track's file, not a track of its own
    replace_track_id: int | None = None


class UploadAlbumIn(Schema):
    """An album the files of a request go into, as the listener chose it among what its files and the catalog say.
    `release_of`: an upload whose catalog record stands on this release — the album is that release then (its kind,
    its catalog id). The cover: the catalog's picture of that upload's record (`cover_of_match`), or the picture
    inside an uploaded file (`cover_of_file`); neither — the album keeps the cover it has."""

    key: str = Field(max_length=600)
    title: str = Field(min_length=1, max_length=512)
    album_artist: str = Field(min_length=1, max_length=512)
    year: int | None = None
    single: bool = False  # a single: one file, the «album» is the track itself (its name is the track's)
    release_of: int | None = None
    cover_of_match: int | None = None
    cover_of_file: int | None = None


class UploadMatchIn(Schema):
    """Which record of the catalog a file is: `ref` — this one, picked by hand; none — look for it again."""

    ref: str | None = Field(default=None, max_length=64)


class UploadCommitIn(Schema):
    tracks: list[UploadTrackIn] = Field(max_length=200)
    albums: list[UploadAlbumIn] = Field(default_factory=list, max_length=200)
    playlist_ids: list[str] = Field(default_factory=list, max_length=50)  # several playlists at once
    star: bool = False  # the imported tracks go into «Любимое» too
    # the playlist that keeps what was uploaded together («Загружено 14 ноября»): the user's playlist of this name,
    # made when there is none — so the parts of one import, and the imports of one day, are one list
    keep_in: str | None = Field(default=None, max_length=200)
    tag_ids: list[int] = Field(default_factory=list, max_length=50)  # ... and get these tags


class UploadCommitOut(Schema):
    album_ids: list[int] = []  # the albums the files went into, in their order
    track_ids: list[int] = []  # the tracks they became
    weak: int = 0  # how many of them have a weak file: «Качество звука» looks for a better one
    # how many were filed under their own names with a record of the catalog only like them: «Качество звука»
    # settles by the sound whether the record is theirs
    unsure: int = 0
    imported: int


# --- playlists -----------------------------------------------------------------------------


class PlaylistOwnerOut(Schema):
    id: int
    name: str


class PlaylistOut(Schema):
    id: str
    name: str
    song_count: int = 0  # the tracks the library has a file of
    pending_count: int = 0  # the playlist's tracks it has no file of yet
    editable: bool = True  # the user's own: renamed, given a picture, deleted («Микс дня» is the Hub's: not)
    duration_s: int = 0
    cover_art: str | None = None
    # the playlist's picture: the user's own, else the one Navidrome makes of its albums (add `&size=`)
    cover_url: str | None = None
    kind: str = "user"  # user: somebody's own; mix: «Микс дня», the Hub's
    # who made it, as an album's artists are named: a list, for a playlist made together; none: the Hub's
    owners: list[PlaylistOwnerOut] = []


class PlaylistRenameIn(Schema):
    name: str = Field(min_length=1, max_length=200)


class PlaylistOfSongOut(PlaylistOut):
    has: bool = False  # the song is in this playlist


class PlaylistMembershipIn(Schema):
    track_id: int
    add: list[str] = Field(default_factory=list, max_length=100)  # playlists to put the song into
    remove: list[str] = Field(default_factory=list, max_length=100)  # ... and to take it out of


class PlaylistOfSongsOut(PlaylistOut):
    count: int = 0  # how many of the asked songs are in this playlist


class PlaylistSongsIn(Schema):
    track_ids: list[int] = Field(min_length=1, max_length=1000)


class PlaylistMembershipManyIn(PlaylistSongsIn):
    add: list[str] = Field(default_factory=list, max_length=100)  # playlists to put the songs into (the missing ones)
    remove: list[str] = Field(default_factory=list, max_length=100)  # ... and to take them all out of


class PlaylistCreateIn(Schema):
    name: str


class PlaylistRemoveIn(Schema):
    track_ids: list[int] = Field(min_length=1, max_length=500)  # the Hub's tracks to take out


# --- the Navidrome library as the player sees it (the PWA in a browser, app/api/medialib.py) ----------------------


class NdSongOut(TrackOut):
    """A Navidrome song as a catalog-like track: `ref` "dz:…" when the Hub knows its Deezer record, else
    "nd:<song>". In /nd/liked, catalog-only favorites may be unowned without an ND id."""

    nd_album_id: str | None = None
    nd_artist_id: str | None = None
    nd_artist_ids: list[str | None] = []  # the library artists of `artists`, in their order (None: unknown)


class FileRowOut(NdSongOut):
    """A track of «Все файлы»: the track as any list shows it (`added_at` — when its file came), and what the page
    sorts it out by."""

    added_by: str | None = None  # who brought it (None: nobody the Hub knows — a file found in the folder)
    mine: bool = False  # the asker brought it
    kept: bool = False  # it is in the asker's «Любимое» or in a playlist of theirs
    no_album: bool = False


class NdAlbumOut(Schema):
    id: str
    title: str
    artist: str
    artist_id: str | None = None
    year: int | None = None
    song_count: int = 0
    duration_s: int = 0
    cover_url: str | None = None
    library_album_id: int | None = None
    release_id: int | None = None
    starred: bool = False
    tracks: list[NdSongOut] | None = None


class NdArtistOut(Schema):
    id: str
    name: str
    album_count: int = 0
    cover_url: str | None = None
    starred: bool = False


class NdArtistPageOut(Schema):
    artist: NdArtistOut
    hub_artist_id: int | None = None
    albums: list[NdAlbumOut] = []
    # the same artist in the catalog — by what the Hub knows of their tracks, else by the very name: their page is
    # the catalog's then
    catalog_ref: str | None = None
    # their tracks in the library (also where they are credited on somebody's album): the page of an artist the
    # catalog does not know is drawn of these
    tracks: list[NdSongOut] = []


class NdLikedOut(Schema):
    songs: list[NdSongOut] = []
    albums: list[NdAlbumOut] = []
    artists: list[NdArtistOut] = []


class LikedArtistOut(Schema):
    artist_id: int
    artist_name: str
    count: int
    songs: list[NdSongOut] = []


class NdHomeOut(Schema):
    recent: list[NdAlbumOut] = []
    frequent: list[NdAlbumOut] = []
    newest: list[NdAlbumOut] = []
    starred: list[NdAlbumOut] = []
    radio: list[NdArtistOut] = []  # artists for «Радиостанции»: liked ones first


class PlaylistPageOut(PlaylistOut):
    tracks: list[NdSongOut] = []  # every track in its place; one without a file has `owned` false


class PlaylistAddIn(Schema):
    track_ids: list[int] = Field(min_length=1, max_length=50_000)  # all of «Любимое» picked, as many as it has


# --- imports from music services ----------------------------------------------------------

ImportMethod = Literal["device", "token", "profile", "password", "link", "saved"]
ImportMode = Literal["economy", "full"]


class ImportIn(Schema):
    source: ImportSource = "yandex"
    method: ImportMethod = "device"
    token: str | None = None  # method "token"
    connection_id: int | None = None  # method "saved": a session belonging to this user
    url: str | None = None  # method "profile": a link to the profile or the login; "link": to a playlist or an album
    # method "password" (VK): used for the sign-in only, never kept beyond it
    login: str | None = None
    password: str | None = None


class ImportAuthIn(Schema):
    """What VK asked for at the sign-in: the code, or what its captcha page answered with (`success_token`)."""

    code: str | None = None
    captcha: str | None = None


class ImportAuthOut(Schema):
    """Sign-in in progress. `device` (Yandex): the user enters `user_code` at `verification_url`. `code` (VK): the
    service sent the user a code, they type it here (`hint`: where it was sent; `wrong`: the last one did not fit).
    `captcha` (VK): the page at `verification_url` has to be passed, what it answers with is given here."""

    kind: Literal["device", "code", "captcha"] = "device"
    user_code: str = ""
    verification_url: str = ""
    hint: str | None = None
    wrong: bool = False
    expires_at: datetime


class ImportStatsOut(Schema):
    tracks: int = 0  # distinct tracks in the selected collections (likes, playlists)
    owned: int = 0  # of them in the library already
    to_download: int = 0  # the rest (an estimate before matching)
    est_bytes: int = 0  # disk space `to_download` takes (320 kbps)
    free_bytes: int | None = None  # free space on the music disk
    pending: int = 0  # rows not matched yet
    exact: int = 0
    probable: int = 0
    not_found: int = 0
    waiting: int = 0  # economy: matched, downloaded once listened to
    downloading: int = 0  # downloads of the import under way
    done: int = 0
    failed: int = 0


class ImportCollectionOut(Schema):
    id: int
    kind: Literal["likes", "playlist", "albums", "artists", "dislikes"]
    title: str
    selected: bool
    count: int
    owned: int = 0
    cover_url: str | None = None
    playlist_id: str | None = None  # the Hub's playlist made of the collection


class ImportDestinationOut(Schema):
    playlist_id: str | None = None  # None for «Любимое»
    name: str


class ImportDownloadActivityOut(Schema):
    id: int
    title: str
    artist: str
    cover_url: str | None = None
    status: Literal["searching", "downloading", "tagging", "importing"]
    progress: float
    provider: str | None = None
    searching: list[str]
    file_saved: bool


class ImportActivityOut(Schema):
    items: list[ImportDownloadActivityOut]
    more: int = 0


class ImportFetchOut(Schema):
    """How the reading of the collection goes (`status` «fetching»): `queued` — waiting for a free hand, `running` —
    being read now (since `since`), `retrying` — an attempt failed (`last_error`), the next is at `next_at`."""

    state: Literal["queued", "running", "retrying"]
    attempt: int
    max_attempts: int
    since: datetime
    last_error: str | None = None
    next_at: datetime | None = None


class ImportOut(Schema):
    id: int
    source: ImportSource
    title: str | None = None
    # auth (waiting for the code) / fetching / preview (choose what to move) / running / done / failed / cancelled
    status: str
    mode: ImportMode
    account: str | None = None
    has_token: bool = False
    keep_token: bool = False
    can_sync: bool = False
    download_albums: bool = False
    auth: ImportAuthOut | None = None
    fetch: ImportFetchOut | None = None
    error: str | None = None
    stats: ImportStatsOut = Field(default_factory=ImportStatsOut)
    collections: list[ImportCollectionOut] = []
    destinations: list[ImportDestinationOut] = []
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ImportStartIn(Schema):
    collection_ids: list[int]  # what to move; the rest is left out
    mode: ImportMode = "economy"
    download_albums: bool = False  # liked albums: download them whole (else only ★ the owned ones)
    keep_token: bool = False  # keep the sign-in for «Обновить»
    copy_likes: bool = True  # false: bring the source's liked tracks as an ordinary playlist
    # «После переноса»: every track of the chosen likes and playlists, once the library has it, also gets…
    star: bool = False  # … a ♥
    playlist_ids: list[str] = Field(default_factory=list, max_length=50)  # … a place in these playlists
    tag_ids: list[int] = Field(default_factory=list, max_length=50)  # … these tags


class ImportItemOut(Schema):
    id: int
    collection_id: int
    position: int
    kind: Literal["track", "album", "artist"]
    artist: str = ""
    title: str = ""
    album: str | None = None
    duration_s: int | None = None
    cover_url: str | None = None
    ref: str | None = None  # catalog track / album / artist
    match: str | None = None  # owned/exact/probable/not_found
    score: float | None = None
    # pending/waiting/queued/done/failed/not_found/skipped
    status: str
    nd_song_id: str | None = None  # in the library: plays from Navidrome
    track_id: int | None = None  # the Hub's track the item turned out to be
    download_item_id: int | None = None
    download_status: str | None = None
    error: str | None = None


class ImportItemsOut(Schema):
    items: list[ImportItemOut]
    total: int


class ImportPickOut(Schema):
    download_item_id: int


# --- misc ---------------------------------------------------------------------------------


class HitmozHealthOut(Schema):
    """The domain of hitmoz the Hub uses, as last checked (`HitmozProvider.health`)."""

    ok: bool
    provider: str | None = None
    domain: str | None = None
    base_url: str | None = None
    configured: str | None = None
    latency_ms: float | None = None
    checked_at: datetime | None = None
    error: str | None = None


class HealthProvidersOut(Schema):
    hitmoz_domain: HitmozHealthOut | None = None
    search: dict[str, str] = {}  # provider -> "ok (n)" / "EMPTY …" / "error: …" (`smoke_test_providers`)


class HealthOut(Schema):
    ok: bool
    navidrome: bool
    providers: HealthProvidersOut | None = None  # the admin's full check only
    version: str = "0.1.0"
    today: date | None = None
    # id of the PWA build the Hub serves (index.html <meta name="hm-build">); pages compare it with their own
    web_build: str | None = None
    capabilities: list[str] = ["typed_favorites_v1", "favorite_compensation_chains_v1",
                               "listening_checkpoints_v1", "launch_events_v1", "wave_origin_v1", "smart_shuffle_v1"]


# --- listening data -------------------------------------------------------------------------------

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


MixMode = Literal["normal", "favorites", "discover"]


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
    artist_refs: list[str] = Field(min_length=1, max_length=50)


# --- «Моя волна» ---------------------------------------------------------------------------------------


class WaveSeedIn(Schema):
    """What a wave starts from: a catalog track, a known search file, a library song or an artist."""

    ref: str | None = Field(default=None, max_length=64)  # "dz:…", "nd:<song>" or "file:<provider>:<id>"
    nd_song_id: str | None = Field(default=None, max_length=64)
    artist_ref: str | None = Field(default=None, max_length=64)  # "dz:…"
    nd_artist_id: str | None = Field(default=None, max_length=64)  # a Navidrome artist (the app's «Радиостанции»)

    by_artist: bool = False  # resolve the artist of the supplied track

    @model_validator(mode="after")
    def _names_one(self) -> WaveSeedIn:
        if not (self.ref or self.nd_song_id or self.artist_ref or self.nd_artist_id):
            raise ValueError("ref, nd_song_id, artist_ref or nd_artist_id is required")
        return self


class WaveStartIn(Schema):
    seed: WaveSeedIn | None = None  # none: the user's own wave, from the taste profile
    mode: MixMode | None = None  # the familiar share, as a mix's; none — the user's mix mode
    # analytics only: where it was started (`home_card`, `track_menu`... `restart`), the client
    # ("pwa", "pwa-app", "app/<version>"), the session the app makes again after a 404
    origin: str | None = Field(default=None, max_length=32, pattern=ORIGIN_PATTERN)
    client: str | None = Field(default=None, min_length=1, max_length=32)
    restart_of: str | None = Field(default=None, max_length=32)


class WaveNextIn(Schema):
    # the events since the previous call (`PlayEventIn` each, validated one by one); stored with context wave:<id>
    played: list[Any] = Field(default_factory=list, max_length=500)
    # refs (as `tracks[].ref`) of the wave's tracks the client still has ahead, not started: the answer replaces them
    queued: list[str] = Field(default_factory=list, max_length=50)


class WaveReserveIn(Schema):
    limit: int = Field(ge=1, le=60)
    exclude: list[Annotated[str, Field(max_length=512)]] = Field(default_factory=list, max_length=200)
    session_id: str | None = Field(default=None, max_length=32)


class WaveTrackOut(TrackOut):
    """A track of the wave: the catalog track (`ref` "dz:…"; a song only the library has — `source` "nd", `ref`
    "nd:<song>") with the library state: `owned` + `nd_song_id` — play the library song, else stream `ref` from the
    Hub (`/api/listen/stream`). A search file seed keeps `source="file"` and its exact `file:…` ref."""

    generator: str  # seed/session_radio/ytm_radio/favorites/...
    generator_title: str
    familiar: bool
    sim: float | None = None


class WaveSeedOut(Schema):
    """What a wave started from: a track (`ref`, `title`) or an artist (`artist_ref` / `nd_artist_id`)."""

    ref: str | None = None
    nd_song_id: str | None = None
    title: str | None = None
    artist: str | None = None
    artist_ref: str | None = None
    nd_artist_id: str | None = None


class WaveOut(Schema):
    session_id: str
    title: str  # «Моя волна», «Волна по треку «…»», «Волна: <артист>»
    mode: MixMode
    seed: WaveSeedOut | None = None  # null: «Моя волна»
    tracks: list[WaveTrackOut] = []  # the next ones (up to 5): they replace the client's `queued`
    pending: bool = False  # sources still answer: the pool grows (an empty `tracks` — ask again in a few seconds)
    recorded: PlayEventsOut | None = None  # what became of `played` (next only)


# --- smart shuffle ------------------------------------------------------------------------------------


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


# --- admin insights (read-only, admin only). Aggregate blocks stay dicts: their keys are in API.md.


class InsightsNamed(Schema):
    """The name of a track: local only, else «Неизвестный трек»."""

    ref: str | None = None
    nd_song_id: str | None = None
    artist: str = ""
    title: str = ""
    owned: bool = False  # the song is in the library


class InsightsTrackName(InsightsNamed):
    key: str | None = None  # nd:<song>, else the catalog ref


InsightsOutcome = Literal["not_played", "started", "heard", "finished", "early_skip", "liked", "disliked"]


class InsightsOutcomeFields(Schema):
    """What became of one offered track: the strongest, by that mix's or session's own launches."""

    outcome: InsightsOutcome
    early_skip_at: float | None = None
    listened_ms: int


class InsightsPeriod(Schema):
    from_: str = Field(alias="from")  # local dates, inclusive
    to: str
    timezone: str


class InsightsUser(Schema):
    id: int
    username: str
    is_admin: bool = False
    excluded: bool = False  # `analytics.exclude_users`: out of the totals


class InsightsOverviewRow(Schema):
    user: InsightsUser
    counted_listens: int
    heard_events: int
    listened_ms: int
    active_days: int
    mixes_built: int
    mix_launches: int
    wave_launches: int
    wave_restarts: int
    likes: int
    dislikes: int
    new_tracks: int
    new_artists: int
    last_activity_at: datetime | None = None
    app_version: str | None = None
    last_seen_at: datetime | None = None


class InsightsOverviewOut(Schema):
    period: InsightsPeriod
    users: list[InsightsOverviewRow]
    totals: dict[str, int]


class InsightsListeningTotals(Schema):
    counted_listens: int
    heard_events: int
    starts: int
    finished: int
    early_skips: int
    late_skips: int
    listened_ms: int
    unique_tracks: int
    unique_artists: int
    new_tracks: int
    new_artists: int
    active_days: int
    likes: int
    unlikes: int
    dislikes_track: int
    dislikes_artist: int
    downloads: int


class InsightsDay(Schema):
    date: str
    heard: int
    listened_ms: int
    by_source: dict[str, int]


class InsightsSourceRow(Schema):
    source: str
    launches: int
    starts: int
    heard: int
    finished: int
    early_skips: int
    listened_ms: int


class InsightsClientRow(Schema):
    client: str
    devices: int
    starts: int
    heard: int
    last_at: datetime | None = None


class InsightsTopTrack(InsightsTrackName):
    heard: int
    listened_ms: int


class InsightsTopArtist(Schema):
    artist: str
    heard: int
    tracks: int


class InsightsDiscovery(InsightsTrackName):
    first_heard_at: datetime
    source: str


class InsightsGeneratorStats(Schema):
    generator: str
    title: str
    offered: int
    started: int
    heard: int
    finished: int
    early_skips: int
    liked: int


class InsightsStartedHeard(Schema):
    started: int
    heard: int


class InsightsMixTotals(Schema):
    built: int
    launched_mixes: int
    launches: int
    started: int
    heard: int
    finished: int
    early_skips: int
    likes: int
    dislikes: int
    familiar: InsightsStartedHeard
    new: InsightsStartedHeard
    by_generator: list[InsightsGeneratorStats]
    adopted: int


class InsightsWaveTotals(Schema):
    launches: int
    restarts: int
    by_origin: dict[str, int]
    by_seed_kind: dict[str, int]
    started: int
    heard: int
    finished: int
    early_skips: int
    likes: int
    dislikes: int
    by_generator: list[InsightsGeneratorStats]
    adopted: int


class InsightsRecommendations(Schema):
    mix: InsightsMixTotals
    wave: InsightsWaveTotals


class InsightsQuality(Schema):
    events_without_context: int
    events_without_playback: int
    scrobbles: int
    legacy_finishes: int
    inferred_launches: int
    inferred_playlist_mixes: int | None = None
    reconstructed_waves: int
    first_event_at: datetime | None = None


class InsightsListeningOut(Schema):
    user_id: int
    period: InsightsPeriod
    totals: InsightsListeningTotals
    by_day: list[InsightsDay]
    by_source: list[InsightsSourceRow]
    heatmap: list[list[int]]  # 7 rows (Monday first) × 24 local hours: counted listens
    clients: list[InsightsClientRow]
    top_tracks: list[InsightsTopTrack]
    top_artists: list[InsightsTopArtist]
    discoveries: list[InsightsDiscovery]
    recommendations: InsightsRecommendations
    quality: InsightsQuality


class InsightsTasteTrackRow(InsightsTrackName):
    s: float
    p: float  # positive_raw
    sat_p: float  # sat(P); P itself for the local v1
    n: float  # negative
    liked: bool
    disliked: bool
    downloaded: bool
    album_liked: bool
    heard30: bool
    familiar: bool
    seed_eligible: bool
    last_heard: datetime | None = None
    last_positive: datetime | None = None
    positive_age: float | None = None
    plays: int
    early_skips: int
    facet_id: str | None = None


class InsightsEmbedderSnapshot(Schema):
    """The embedder as it answered: the space it is in; for a mix, also what it scored and how long it took."""

    space_id: str | None = None
    model: str | None = None
    scored: int | None = None
    embedded: int | None = None
    seconds: float | None = None


# why there was no embedder, in words: "off", "down", "timeout", "v1", "down/off", "down: <error>"
InsightsEmbedder = str | InsightsEmbedderSnapshot | None


class InsightsFacetMember(InsightsNamed):
    key: str
    s: float


class InsightsTasteFacet(Schema):
    id: str
    weight: float
    artists: list[str]
    size: int
    top_members: list[InsightsFacetMember]


class InsightsSeed(InsightsNamed):
    key: str
    s: float
    facet_id: str | None = None


class InsightsOnboardingArtist(Schema):
    ref: str
    name: str


class InsightsTasteArtist(Schema):
    key: str
    name: str
    score: float
    listens: int
    liked: bool
    disliked: bool


class InsightsTasteOut(Schema):
    user_id: int
    model: Literal["v1", "v2"]
    model_note: str | None = None
    now: datetime
    timezone: str
    evidence: float
    maturity: float | None = None
    active_units: float | None = None
    active_days: int | None = None
    counts: dict[str, int]
    facets: list[InsightsTasteFacet] | None = None  # null: the embedder is off/down (see `embedder`)
    embedder: InsightsEmbedder = None
    seeds_today: list[InsightsSeed]
    onboarding_reserve: int
    onboarding_artists: list[InsightsOnboardingArtist]
    seeds_note: str
    top_artists: list[InsightsTasteArtist]
    limitations: list[str]


class InsightsTasteTracksOut(Schema):
    model: Literal["v1", "v2"]
    now: datetime
    embedder: InsightsEmbedder = None
    total: int
    offset: int
    rows: list[InsightsTasteTrackRow]


class InsightsContribution(Schema):
    kind: str  # finish/skip/start/like/dislike/dislike_legacy/download/album_like
    ts: datetime | None = None
    event_id: str | None = None
    side: Literal["P", "N", "0"]
    base: float
    age: float | None = None
    w: float
    value: float  # added to P (side P) or to N (side N, a positive amount)
    context: str | None = None
    client: str | None = None
    position_s: float | None = None
    duration_s: float | None = None
    note: str | None = None


class InsightsTrackArtist(InsightsTasteArtist):
    """The artist of a track in the taste: what its score is made of."""

    positive_sum: float
    negative_sum: float
    tracks_part: float
    likes_part: float
    tracks: int
    this_track: float
    formula: str


class InsightsRest(Schema):
    recent_until: datetime | None = None
    favorites_after: datetime | None = None
    stash_after: datetime | None = None


class InsightsTrackInMix(InsightsOutcomeFields):
    mix_id: int
    created_at: datetime
    state: str
    position: int
    generator: str | None = None
    generator_title: str | None = None
    score: float | None = None


class InsightsTrackInWave(InsightsOutcomeFields):
    session_id: str
    first_handed_at: datetime
    position: int
    generator: str | None = None
    score: float | None = None
    value: float | None = None


class InsightsTasteTrackOut(InsightsTasteTrackRow):
    model: Literal["v1", "v2"]
    now: datetime
    starts: int
    finishes: int
    late_skips: int
    contributions: list[InsightsContribution]
    formula: str
    artist_taste: InsightsTrackArtist | None = None  # the track's artist in the taste
    rest: InsightsRest
    facet_cos: dict[str, float] | None = None  # facet id -> cosine; None without the embedder
    mixes: list[InsightsTrackInMix]
    waves: list[InsightsTrackInWave]


class InsightsMapFacet(Schema):
    id: str
    weight: float
    artists: list[str]
    x: float  # the facet center on the PCA axes
    y: float
    fx: float  # the anchor of the «Грани» layout
    fy: float
    color_index: int


class InsightsMapPoint(Schema):
    key: str
    artist: str = ""
    title: str = ""
    layers: list[Literal["profile", "mix", "wave"]]
    x: float
    y: float
    fx: float
    fy: float
    s: float | None = None
    p: float | None = None
    n: float | None = None
    facet_id: str | None = None
    facet_cos: list[float]  # in the order of `facets`
    seed: bool = False
    liked: bool = False
    disliked: bool = False
    negative: bool = False
    familiar: bool | None = None
    generator: str | None = None
    generator_title: str | None = None
    mix_position: int | None = None
    wave_position: int | None = None
    outcome: InsightsOutcome | None = None


class InsightsMapMissing(Schema):
    key: str
    artist: str = ""
    title: str = ""
    layers: list[str]


class InsightsMapOut(Schema):
    available: bool
    reason: str | None = None  # model_v1 / embedder_off / embedder_down / embedder_timeout / embedder_stale_space
    space_id: str | None = None
    basis: Literal["global", "user"]
    explained: list[float]  # share of the variance of the two axes
    facets: list[InsightsMapFacet]
    points: list[InsightsMapPoint]
    missing: list[InsightsMapMissing]  # no sound vector: listed, not drawn
    truncated: bool
    mix_id: int | None = None
    wave_id: str | None = None
    layout_note: str


class InsightsMatrixUser(Schema):
    id: int
    username: str


class InsightsMatrixCell(Schema):
    s: float
    p: float | None = None
    n: float | None = None
    liked: bool
    disliked: bool
    heard: int


class InsightsMatrixRow(Schema):
    key: str
    artist: str
    title: str | None = None
    owned: bool | None = None
    cells: dict[str, InsightsMatrixCell]  # user id ->
    sum_pos: float
    min: float
    max: float
    users_positive: int
    users_negative: int


class InsightsMatrixOut(Schema):
    model: Literal["v1", "v2"]
    by: Literal["track", "artist"]
    now: datetime
    users: list[InsightsMatrixUser]
    rows: list[InsightsMatrixRow]
    total: int
    offset: int


class InsightsTopGenerator(Schema):
    generator: str
    title: str
    songs: int


class InsightsMixRow(Schema):
    id: int
    created_at: datetime
    closed_at: datetime | None = None
    status: str
    title: str
    mode: str
    mode_title: str
    taste_model: str | None = None
    size: int
    downloaded: int
    launches: int
    started: int
    heard: int
    finished: int
    early_skips: int
    likes: int
    dislikes: int
    top_generators: list[InsightsTopGenerator]


class InsightsGeneratorRun(Schema):
    generator: str
    title: str
    tracks: int | None = None
    used: int | None = None
    seconds: float | None = None
    error: str | None = None
    off: bool = False


class InsightsFunnel(Schema):
    generators: list[InsightsGeneratorRun] | None = None
    candidates: int | None = None
    rejected: dict[str, int] | None = None
    kept: int | None = None
    sound_scored: int | None = None
    active: int
    familiar: int
    new: int
    reserve: int
    failed: int
    launches: int
    started: int
    heard: int
    finished: int
    early_skips: int
    liked: int
    disliked: int


class InsightsMixSeed(InsightsNamed):
    key: str
    facet_id: str | None = None


class InsightsMixFacet(Schema):
    id: str
    weight: float
    artists: list[str]
    size: int


class InsightsScoreParts(Schema):
    generators: float
    sound: float
    popularity: float
    track_penalty: float
    artist_penalty: float
    maturity: float | None = None
    total: float


class InsightsItemProfile(Schema):
    key: str
    s: float
    positive: float | None = None
    negative: float | None = None
    artist_score: float | None = None
    familiar: bool


class InsightsMixItem(InsightsTrackName, InsightsOutcomeFields):
    position: int
    state: str  # active / reserve / failed
    familiar: bool
    generator: str | None = None
    generator_title: str | None = None
    gens: dict[str, float] | None = None
    score: float | None = None
    score_parts: InsightsScoreParts | None = None
    sim: float | None = None
    rank: int | None = None
    profile: InsightsItemProfile | None = None
    downloaded_for_mix: bool
    cleanup: str | None = None
    heard_outside: bool


class InsightsLaunch(Schema):
    id: str
    started_at: datetime
    attribution: str | None = None
    origin: str | None = None
    client: str | None = None
    tracks_started: int
    started: int
    heard: int
    finished: int
    early_skips: int
    late_skips: int
    likes: int
    dislikes: int
    listened_ms: int


class InsightsMixOut(InsightsMixRow):
    description: str
    nd_playlist_id: str | None = None
    funnel: InsightsFunnel
    seeds: list[InsightsMixSeed]
    seed_labels: list[str] | None = None
    facets: list[InsightsMixFacet] | None = None
    maturity: float | None = None
    embedder: InsightsEmbedder = None
    build_seconds: float | None = None
    items: list[InsightsMixItem]
    launch_list: list[InsightsLaunch]
    artists: int


class InsightsWaveRow(Schema):
    session_id: str
    created_at: datetime
    last_activity_at: datetime
    origin: str | None = None  # null: not recorded (old clients)
    client: str | None = None
    restart_of: str | None = None
    restart: bool
    seed_kind: str  # own/track/track_artist/artist/library_artist/file/unknown
    seed: WaveSeedOut | None = None
    mode: str | None = None
    taste_model: str | None = None
    next_calls: int | None = None
    handed: int | None = None
    tracks_started: int
    started: int
    heard: int
    finished: int
    early_skips: int
    late_skips: int
    likes: int
    dislikes: int
    listened_ms: int
    downloads: int | None = None
    cleared: bool
    reconstructed: bool  # known only by its events: seed and origin unknown


class InsightsWavesOut(Schema):
    total: int
    offset: int
    rows: list[InsightsWaveRow]
    launches: int
    restarts: int
    by_origin: dict[str, int]
    by_seed_kind: dict[str, int]


class InsightsWaveGenerator(Schema):
    title: str
    tracks: int | None = None
    seconds: float | None = None
    error: str | None = None
    off: bool = False


class InsightsWaveItem(InsightsTrackName, InsightsOutcomeFields):
    position: int
    first_handed_at: datetime
    last_handed_at: datetime
    handed_count: int
    generator: str | None = None
    generator_title: str | None = None
    gens: dict[str, float] | None = None
    familiar: bool | None = None
    score: float | None = None
    sim: float | None = None
    value: float | None = None


class InsightsWaveEvent(Schema):
    ts: datetime
    kind: str
    track: InsightsTrackName
    position_s: float | None = None
    client: str | None = None


class InsightsWaveOut(InsightsWaveRow):
    gens: dict[str, InsightsWaveGenerator]
    seeds_used: list[str] | None = None
    items: list[InsightsWaveItem]
    events: list[InsightsWaveEvent]
