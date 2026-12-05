"""PostgreSQL schema of the Hub."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, column_property, mapped_column, relationship, validates


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def naive(value: datetime | None) -> datetime | None:
    """UTC without a zone, the way the Hub keeps its times."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


# The words some columns hold, one of a few each: the API says them as they are
RecentKind = Literal["query", "track", "album", "artist"]  # a line of the search's «Недавнее»
FileEventKind = Literal["added", "main", "trashed", "restored", "lost"]  # a line of a track's files' journal
TidyKind = Literal["title", "cyrillic", "version", "double", "listen", "artist", "twin", "profile", "vtail", "lyrics",
                   "uncensor", "import_match", "album_edition"]  # `tidy.kinds.KINDS`
TidySection = Literal["names", "twins", "versions", "artists", "albums", "lyrics", "imports"]  # `tidy.kinds.SECTIONS`
TidySubjectType = Literal["track", "album", "artist", "release"]
TidyState = Literal["open", "accepted", "rejected", "reverted"]
AuthStage = Literal["waiting", "validating", "connected", "failed"]  # a sign-in to a service in progress
LyricsKind = Literal["word", "synced", "plain", "none"]  # timed by the word, by the line, not timed, not found
LyricsReadStatus = Literal["found", "none", "instrumental", "timeout", "error"]  # what a source said when asked
IntegrationProvider = Literal["spotify", "yandex", "lastfm", "listenbrainz"]  # a service an account is connected to
TagMark = Literal["yes", "no"]  # a tag in a filter: the tracks must have it / must not
TagGroup = Literal["lang", "genre", "own"]  # of a tag: a language, a genre — set by the Hub — or the user's own


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB}


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    nd_username: Mapped[str] = mapped_column(Text)
    nd_password_enc: Mapped[str] = mapped_column(Text)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # the confirmed email the account registered with (lower case): sign-in by it, too
    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    tg_with_lyrics: Mapped[bool] = mapped_column(Boolean, default=False)  # send the track's text with it by default


# Match Navidrome's ASCII case folding.
ND_USERNAME_KEY = func.lower(User.nd_username.collate("C"))
Index("uq_users_nd_username_key", ND_USERNAME_KEY, unique=True)


def nd_username_key(name: str) -> str:
    return name.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))


class SearchHistory(Base):
    """«Недавнее» of the search, shared by the account's browsers and the embedded app: what was opened from the
    results — a track, an album, an artist — and the queries asked for with Enter. What is merely typed is not kept."""

    __tablename__ = "search_history"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    # one line per thing: "q:<the query, casefolded>" or "<kind>:<ref>"
    key: Mapped[str] = mapped_column(String(1024), primary_key=True)
    kind: Mapped[RecentKind] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(512))  # the query itself, or the name of what was opened
    subtitle: Mapped[str | None] = mapped_column(String(512), nullable=True)  # whose it is
    ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cover_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    link: Mapped[str | None] = mapped_column(String(512), nullable=True)  # the page of the app a tap opens
    searched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Invite(Base):
    """One-time registration code the admin hands to a person (FR-1: accounts only by invitation)."""

    __tablename__ = "invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)  # normalized: upper case, no dashes
    note: Mapped[str] = mapped_column(String(128), default="")  # who it is for
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)
    used_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class EmailCode(Base):
    """A code sent to an email for registration without an invite: whoever reads the letter owns the address."""

    __tablename__ = "email_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), index=True)  # lower case
    code_hash: Mapped[str] = mapped_column(String(64))  # HMAC of the email and the code
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)  # wrong codes typed
    used_at: Mapped[datetime | None] = mapped_column(DateTime)


class AiUsage(Base):
    """Every paid AI call: the admin's spending report. `user_id` None: the Hub's own work, nobody asked for it
    (`tidy` — «Наведение порядка»)."""

    __tablename__ = "ai_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # mix / tidy
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the cookie token
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class Album(Base):
    """Album as the Hub manages it. `uid` is written into files as HOMEMUSIC_ALBUM_ID (Navidrome album PID)."""

    __tablename__ = "albums"

    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[str] = mapped_column(String(36), unique=True)
    title: Mapped[str] = mapped_column(String(512))
    album_artist: Mapped[str] = mapped_column(String(512))
    year: Mapped[int | None] = mapped_column(Integer)
    release_type: Mapped[str | None] = mapped_column(String(32))  # album/single/ep/compilation
    deezer_album_id: Mapped[str | None] = mapped_column(String(32), index=True)
    upc: Mapped[str | None] = mapped_column(String(32))
    genre: Mapped[str | None] = mapped_column(String(128))
    cover_path: Mapped[str | None] = mapped_column(String(1024))  # relative to library/, cover.jpg in album dir
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AlbumName(Base):
    __tablename__ = "album_names"
    __table_args__ = (UniqueConstraint("album_id", "key", name="uq_album_names"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(512))
    key: Mapped[str] = mapped_column(String(512))
    source: Mapped[str] = mapped_column(String(16), default="manual")


class CatalogReleaseMatch(Base):
    __tablename__ = "catalog_release_matches"

    ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    group_ref: Mapped[str] = mapped_column(String(128), index=True)
    album_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    search_key: Mapped[str] = mapped_column(Text)


class CatalogRelease(Base):
    """A release with its own Hub ID, including releases without library files."""

    __tablename__ = "catalog_releases"

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("albums.id", ondelete="SET NULL"), index=True)
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("catalog_releases.id", ondelete="SET NULL", deferrable=True), index=True)
    edition_of_id: Mapped[int | None] = mapped_column(ForeignKey("catalog_releases.id", ondelete="SET NULL"), index=True)
    album_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class CatalogReleaseRef(Base):
    __tablename__ = "catalog_release_refs"

    ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    release_id: Mapped[int] = mapped_column(ForeignKey("catalog_releases.id", ondelete="CASCADE"), index=True)
    album_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class CatalogReleaseTrackLink(Base):
    __tablename__ = "catalog_release_track_links"
    __table_args__ = (
        CheckConstraint("(relation = 'same' AND label IS NULL) OR (relation = 'version' AND label IS NOT NULL)",
                        name="ck_catalog_release_track_relation"),
        Index("ix_catalog_release_track_original", "album_track_ref", "relation"),
    )

    release_id: Mapped[int] = mapped_column(ForeignKey("catalog_releases.id", ondelete="CASCADE"), primary_key=True)
    track_ref: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    album_track_ref: Mapped[str] = mapped_column(String(64))
    relation: Mapped[str] = mapped_column(String(8))
    label: Mapped[str | None] = mapped_column(String(64))


class ArtistCatalogRelease(Base):
    __tablename__ = "artist_catalog_releases"

    profile_ref: Mapped[str] = mapped_column(ForeignKey("artist_refs.ref", ondelete="CASCADE"), primary_key=True)
    release_ref: Mapped[str] = mapped_column(ForeignKey("catalog_release_refs.ref", ondelete="CASCADE"), primary_key=True,
                                            index=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    listed: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class CatalogCorrection(Base):
    __tablename__ = "catalog_corrections"
    ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    field: Mapped[str] = mapped_column(String(32), primary_key=True)
    before: Mapped[str] = mapped_column(Text)
    value: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(32))
    url: Mapped[str] = mapped_column(Text)
    audio_ref: Mapped[str | None] = mapped_column(String(128))
    original_date: Mapped[str | None] = mapped_column(String(10))
    by: Mapped[str] = mapped_column(String(12), default="rule")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Track(Base):
    """A song the Hub knows (ARCHITECTURE.md). It can have zero or more `TrackFile` rows. The main file plays."""

    __tablename__ = "tracks"
    __table_args__ = (Index("ix_tracks_fingerprint", "fingerprint"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("albums.id", ondelete="SET NULL"), index=True)
    artist: Mapped[str] = mapped_column(String(512))
    title: Mapped[str] = mapped_column(String(512))
    album: Mapped[str | None] = mapped_column(String(512))
    album_artist: Mapped[str | None] = mapped_column(String(512))
    track_no: Mapped[int | None] = mapped_column(Integer)
    disc_no: Mapped[int | None] = mapped_column(Integer)
    year: Mapped[int | None] = mapped_column(Integer)
    genre: Mapped[str | None] = mapped_column(String(128))
    duration_s: Mapped[int | None] = mapped_column(Integer)
    # Source order determines the spelling shown for equivalent genre labels.
    genre_sources: Mapped[dict[str, list[str]] | None] = mapped_column(JSON)
    genres_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    isrc: Mapped[str | None] = mapped_column(String(16), index=True)
    # Source record used for the current metadata snapshot. Confirmed catalog refs are stored separately.
    ref: Mapped[str | None] = mapped_column(String(64), unique=True)
    explicit: Mapped[bool | None] = mapped_column(Boolean)
    # who made the beat, where the track's name said so («(prod. by X)»): not a performer, not part of the name
    # (app/library/titles.py)
    producer: Mapped[str | None] = mapped_column(String(300))
    fingerprint: Mapped[str] = mapped_column(String(1024))  # normalized "artist|title"
    # what the catalog said of the song when the track was made (a `CatalogTrack`): its cover, its album and
    # artists there. A track without a file is drawn from this; None — the catalog does not know the song
    catalog: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    # a listener put its name right (app/library/edits.py): the lists the catalog answers show this name then
    renamed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # it has a cover of its own (`track_covers`); the key changes with the picture, for the caches of a page
    cover_key: Mapped[str | None] = mapped_column(String(16))
    # the last tail of its name that is its version though no word of a version says so («(Night)» of «Valak
    # Mountain (Night)»), as the AI or a person told (`app/library/version_tail.py`); the rest the rule reads
    version: Mapped[str | None] = mapped_column(String(200))
    # its files: given with a new track they are saved with it. Never read through here (a query names them)
    files: Mapped[list[TrackFile]] = relationship(lazy="raise", passive_deletes=True, cascade="save-update, merge")


class AlbumSplitDismissal(Base):
    """«Это разные альбомы»: albums of one name a listener said are separate releases. `key` — their ids, sorted,
    joined by commas: a group that gains or loses an album is a new question."""

    __tablename__ = "album_split_dismissals"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(1024), unique=True)
    album_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrackCard(Base):
    """A track as every list shows it, kept (`app.library.cards`; migration 30a000000004 says how it is kept fresh)."""

    __tablename__ = "track_cards"
    __table_args__ = (
        Index("ix_track_cards_deps", "deps", postgresql_using="gin"),
        Index("ix_track_cards_dirty", "track_id", postgresql_where=text("dirty")),
        Index("ix_track_cards_valid_until", "valid_until", postgresql_where=text("valid_until IS NOT NULL")),
    )

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    card: Mapped[dict[str, Any]] = mapped_column(JSONB)
    deps: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    nd_digest: Mapped[str | None] = mapped_column(String(32))  # Navidrome's song as the card was drawn from it
    valid_until: Mapped[datetime | None] = mapped_column(DateTime)  # a search it tells of runs out then
    dirty: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    gen: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    built_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrackFile(Base):
    """A file of the library of a track. `uid` is written into the file as HOMEMUSIC_TRACK_ID (Navidrome's track
    PID); `nd_song_id` — the song Navidrome made of the file, known after its scan. One file of a track is its main
    one (`main`): the one that plays, goes to the offline copies and is the track's song in Navidrome; the others
    are kept beside it (a version without the censor's cuts picked next to the old one). What happens to a track's
    files is written in their journal (`TrackFileEvent`, `app.library.files`)."""

    __tablename__ = "track_files"
    __table_args__ = (Index("uq_track_files_main", "track_id", unique=True, postgresql_where=text("main")),
                      UniqueConstraint("nd_song_id", name="uq_track_files_nd_song_id"))  # a song of Navidrome is one file

    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)
    uid: Mapped[str] = mapped_column(String(36), unique=True)
    path: Mapped[str] = mapped_column(String(1024), unique=True)  # relative to library/, forward slashes
    nd_song_id: Mapped[str | None] = mapped_column(String(64))
    bitrate_kbps: Mapped[int | None] = mapped_column(Integer)
    codec: Mapped[str | None] = mapped_column(String(16))
    source: Mapped[str | None] = mapped_column(String(32))  # hitmoz/hitmos_fm/ytdlp/upload/manual
    source_url: Mapped[str | None] = mapped_column(String(2048))
    source_upload_date: Mapped[date | None] = mapped_column(Date)
    acquired_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    warnings: Mapped[list[str]] = mapped_column(JSONB, default=list)
    # the picture of its sound (app/library/acoustic.py): None — not drawn yet, empty — it could not be
    chroma: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    compared: Mapped[bool] = mapped_column(Boolean, default=False)  # its sound compared with the files of about its length
    added_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    main: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class RecordingLikeness(Base):
    """How alike two files of the library sound (`app.library.acoustic`): 0.93 and over — one recording; between
    0.87 and that — perhaps one (a remaster, another master: a person listens); from 0.80 — recordings over one
    music (a version in another language, a cover over the original's backing). Pairs less alike are not kept. Each
    pair once, the lower file id first; a file gone takes its pairs along."""

    __tablename__ = "recording_likeness"
    __table_args__ = (CheckConstraint("file_a < file_b", name="ck_recording_likeness_order"),)

    file_a: Mapped[int] = mapped_column(ForeignKey("track_files.id", ondelete="CASCADE"), primary_key=True)
    file_b: Mapped[int] = mapped_column(ForeignKey("track_files.id", ondelete="CASCADE"), primary_key=True, index=True)
    likeness: Mapped[float] = mapped_column(Float)


class TrackFileEvent(Base):
    """The journal of a track's files (`app.library.files`): a file came (`added`: downloaded, uploaded, picked,
    found better), was made the main one (`main`), went to the trash folder (`trashed`: where it lies, while it is
    kept there) or came back from it (`restored`), or was found gone from the disk (`lost`). `file` is the file as it was then (its row's fields): a file in
    the trash has no row of its own, and is brought back from this. `why` — what did it: `download`, `upload`,
    `picked`, `upgrade`, `listener`, `revert`, `missing`."""

    __tablename__ = "track_file_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    kind: Mapped[FileEventKind] = mapped_column(String(12))
    file_id: Mapped[int | None] = mapped_column(ForeignKey("track_files.id", ondelete="SET NULL"), index=True)
    file: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    why: Mapped[str] = mapped_column(String(16), default="")
    trash_path: Mapped[str | None] = mapped_column(String(2048))  # `trashed`: where the file lies (absolute)
    # the main file before (`added` as the main one, `main`): its song — the ♥ of the track moves to the new one in
    # Navidrome once it has scanned it (`files.move_stars`); None once moved, or when there was none
    star_from: Mapped[str | None] = mapped_column(String(64))
    download_item_id: Mapped[int | None] = mapped_column(ForeignKey("download_items.id", ondelete="SET NULL"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


# What plays a track, read with the track: the Navidrome song and the path of its main file (none: the track has
# no file, or Navidrome has not scanned it yet). Read-only — a file is changed through `app.library.files`.
Track.nd_song_id = column_property(
    select(TrackFile.nd_song_id).where(TrackFile.track_id == Track.id, TrackFile.main)
    .correlate_except(TrackFile).scalar_subquery())
Track.path = column_property(
    select(TrackFile.path).where(TrackFile.track_id == Track.id, TrackFile.main)
    .correlate_except(TrackFile).scalar_subquery())


class CatalogCache(Base):
    __tablename__ = "catalog_cache"

    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ttl_s: Mapped[int] = mapped_column(Integer)


class DownloadBatch(Base):
    __tablename__ = "download_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    origin: Mapped[str] = mapped_column(String(16))  # search/catalog/assistant
    title: Mapped[str | None] = mapped_column(String(512))
    target_playlist_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


ITEM_STATUSES = (
    "queued", "searching", "downloading", "tagging", "importing", "done", "failed", "needs_review", "cancelled",
)


class DownloadItem(Base):
    __tablename__ = "download_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("download_batches.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    query_json: Mapped[dict[str, Any]] = mapped_column(JSONB)  # TrackQuery + catalog refs (deezer ids, album info)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    progress: Mapped[float] = mapped_column(Float, default=0)
    provider: Mapped[str | None] = mapped_column(String(32))
    chosen_candidate_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    search_sources_json: Mapped[dict[str, str] | None] = mapped_column(JSONB)
    candidates_json: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    # the journal: its steps in order ({t, kind: info/ok/warn/bad, text, cand?}) — `jobs.downloads.step`
    log_json: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    error: Mapped[str | None] = mapped_column(Text)
    # what the error is, for the page to tell by (not its words): `ERROR_KINDS`; none — whatever the words say
    error_kind: Mapped[str | None] = mapped_column(String(32))
    warnings: Mapped[list[str]] = mapped_column(JSONB, default=list)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), index=True)
    # the transfer it was made for (the Hub's own download, not shown among the user's): its counts are read by it
    import_id: Mapped[int | None] = mapped_column(ForeignKey("imports.id", ondelete="SET NULL"), index=True)
    force: Mapped[bool] = mapped_column(Boolean, default=False)  # explicit re-download (new file next to locked one)
    # taken off the «Загрузки» list by the user; the row stays: a playlist's order, an import and a mix lean on it
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    @validates("error")
    def _error_said(self, _key: str, value: str | None) -> str | None:
        """Other words of an error are another error: its kind is told anew with them, or there is none."""
        if value != self.error:
            self.error_kind = None
        return value



class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_pick", "status", "run_after"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued/running/done/failed
    # higher first; imports run below 0 (`queue.PRIORITY_IMPORT`) and never take every worker
    priority: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    run_after: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    locked_by: Mapped[str | None] = mapped_column(String(64))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    staging_path: Mapped[str] = mapped_column(String(1024))  # relative to staging/
    orig_name: Mapped[str] = mapped_column(String(512))
    size: Mapped[int] = mapped_column(Integer, default=0)
    probed_tags_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="uploaded")  # uploaded/imported/failed/discarded
    error: Mapped[str | None] = mapped_column(Text)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # the picture of its sound and its length: by them it is told to be a recording the library has
    chroma: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    duration_s: Mapped[float | None] = mapped_column(Float)


class Upgrade(Base):
    """A better file looked for in the place of a weak one (app/library/upgrade.py). `state`: queued — waiting its
    turn; searching — being looked for; found — a file is kept aside (`staged_path`) for the listener to say;
    replaced — it took the old file's place; none — nothing better (`note`: why); kept — the listener declined."""

    __tablename__ = "upgrades"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("download_items.id", ondelete="SET NULL"), index=True)
    state: Mapped[str] = mapped_column(String(16), default="queued")
    # what is looked for: "better" — a better file of the track; "identify" — whether the track is the catalog's
    # record `meta_json` (a download's meta of it), told by the sound of that record's file
    kind: Mapped[str] = mapped_column(String(16), default="better")
    meta_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    staged_path: Mapped[str | None] = mapped_column(String(1024))  # relative to staging/
    codec: Mapped[str | None] = mapped_column(String(16))  # of the file found
    bitrate_kbps: Mapped[int | None] = mapped_column(Integer)
    likeness: Mapped[float | None] = mapped_column(Float)  # how alike the two files sound, 0…1
    provider: Mapped[str | None] = mapped_column(String(32))
    source_url: Mapped[str | None] = mapped_column(String(2048))
    note: Mapped[str | None] = mapped_column(Text)
    was_codec: Mapped[str | None] = mapped_column(String(16))  # of the file it had
    was_kbps: Mapped[int | None] = mapped_column(Integer)
    # that file gone to the trash folder (`TrackFileEvent` «trashed»): heard beside the new one, and brought back
    # from there while it is kept
    was_event_id: Mapped[int | None] = mapped_column(ForeignKey("track_file_events.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class IntegrationConnection(Base):
    """A provider account owned by one Hub user, or a server-wide application key."""

    __tablename__ = "integration_connections"
    __table_args__ = (
        UniqueConstraint("provider", "owner_user_id", "subject"),
        CheckConstraint("NOT shared OR provider IN ('yandex', 'spotify', 'lastfm')"),
        CheckConstraint("owner_user_id IS NOT NULL OR provider = 'lastfm' OR "
                        "(provider = 'spotify' AND NOT shared AND state = 'unclaimed')"),
        Index("uq_integration_lastfm", "provider", unique=True, postgresql_where=text("provider = 'lastfm'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[IntegrationProvider] = mapped_column(String(20))
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subject: Mapped[str | None] = mapped_column(String(256))
    account: Mapped[str | None] = mapped_column(String(256))
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    retained: Mapped[bool] = mapped_column(Boolean, default=True)
    state: Mapped[str] = mapped_column(String(24), default="connected")
    plan: Mapped[str | None] = mapped_column(String(20))
    connected_at: Mapped[datetime | None] = mapped_column(DateTime)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    # the requests made with this account go through this proxy (`app.outbound`); none: the service's own, or direct
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxies.id", ondelete="SET NULL"), index=True)


class Proxy(Base):
    """A proxy the Hub's requests to outside services may go through (`app.outbound`): of an account
    (`IntegrationConnection.proxy_id`) or of a whole service (`ServiceProxy`)."""

    __tablename__ = "proxies"
    __table_args__ = (
        CheckConstraint("port BETWEEN 1 AND 65535"),
        CheckConstraint("protocol IN ('http', 'https', 'socks5', 'socks5h')"),
        UniqueConstraint("host", "port", "login", postgresql_nulls_not_distinct=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str | None] = mapped_column(String(100))
    protocol: Mapped[str] = mapped_column(String(10), default="http", server_default="http")
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    login: Mapped[str | None] = mapped_column(String(255))
    password_enc: Mapped[str | None] = mapped_column(Text)  # `app.security.encrypt`
    # what the last check saw (`POST /api/admin/proxies/{id}/check`): the address the services see, its country
    ip: Mapped[str | None] = mapped_column(String(64))
    country_code: Mapped[str | None] = mapped_column(String(2))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    check_ok: Mapped[bool | None] = mapped_column(Boolean)
    check_error: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ServiceProxy(Base):
    """Every request to a service without an account of its own proxy goes through this one."""

    __tablename__ = "service_proxies"

    service: Mapped[str] = mapped_column(String(32), primary_key=True)
    proxy_id: Mapped[int] = mapped_column(ForeignKey("proxies.id", ondelete="CASCADE"), index=True)


class OutboundRequest(Base):
    """A request of the Hub to an outside service (`app.outbound`): kept `outbound.KEEP_DAYS`. No body, no values
    of the query — only its names: tokens and keys travel there."""

    __tablename__ = "outbound_requests"
    __table_args__ = (
        Index("ix_outbound_requests_service_at", "service", "started_at"),
        Index("ix_outbound_requests_proxy_at", "proxy_id", "started_at"),
        Index("ix_outbound_requests_connection_at", "connection_id", "started_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    service: Mapped[str] = mapped_column(String(32))
    method: Mapped[str] = mapped_column(String(10))
    host: Mapped[str] = mapped_column(String(255))
    path: Mapped[str] = mapped_column(String(500))  # with the names of its query, not the values
    purpose: Mapped[str | None] = mapped_column(String(100))  # the job, the page, the loop it was made for
    auth: Mapped[str | None] = mapped_column(String(10))  # "account" | "key" | None
    connection_id: Mapped[int | None] = mapped_column(ForeignKey("integration_connections.id", ondelete="SET NULL"))
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxies.id", ondelete="SET NULL"))
    status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(300))
    elapsed_ms: Mapped[int] = mapped_column(Integer)
    bytes: Mapped[int | None] = mapped_column(BigInteger)
    process: Mapped[str | None] = mapped_column(String(10))  # «api» | «worker» | «all»


class ServiceCheck(Base):
    """What a check of an outside service found (`app.checks`): the real work of the Hub (`source` «live»: a
    download, a catalog page, a text found — a minute's worth in one row, `count`) or the nightly check of what the
    day did not show (`source` «probe»). Kept `checks.KEEP_DAYS`."""

    __tablename__ = "service_checks"
    __table_args__ = (Index("ix_service_checks_check_at", "check", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    check: Mapped[str] = mapped_column(String(64))  # «youtube.search», «spotify.album», «lyrics.lrclib»
    at: Mapped[datetime] = mapped_column(DateTime, index=True)
    ok: Mapped[bool] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(8))  # «live» | «probe»
    detail: Mapped[str | None] = mapped_column(String(300))  # what went wrong, or what was found
    elapsed_ms: Mapped[int | None] = mapped_column(Integer)
    count: Mapped[int] = mapped_column(Integer, default=1)


class ServiceShape(Base):
    """The fields a service's answers came with (`app.checks.paths`), each with when it was last there and how many
    answers had been seen then: a field no answer has had for a while is one the service stopped sending."""

    __tablename__ = "service_shapes"

    check: Mapped[str] = mapped_column(String(64), primary_key=True)
    seen: Mapped[int] = mapped_column(Integer, default=0)  # answers looked at
    paths: Mapped[dict[str, Any]] = mapped_column(default=dict)  # path -> [last seen (iso), `seen` then]
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class IntegrationCredential(Base):
    __tablename__ = "integration_credentials"

    connection_id: Mapped[int] = mapped_column(ForeignKey("integration_connections.id", ondelete="CASCADE"),
                                               primary_key=True)
    encrypted: Mapped[str] = mapped_column(Text)


class IntegrationAuthAttempt(Base):
    __tablename__ = "integration_auth_attempts"

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    stage: Mapped[AuthStage] = mapped_column(String(24), default="waiting")
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class ListenBrainzSync(Base):
    __tablename__ = "listenbrainz_sync"

    connection_id: Mapped[int] = mapped_column(ForeignKey("integration_connections.id", ondelete="CASCADE"),
                                               primary_key=True)
    sent_until: Mapped[datetime | None] = mapped_column(DateTime)


class Import(Base):
    """Moving a user's collection over from a music service (Yandex Music now; Spotify, YouTube Music later)."""

    __tablename__ = "imports"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(16))  # yandex
    method: Mapped[str] = mapped_column(String(16))  # device/token/profile
    # auth/fetching/preview/running/paused/done/failed/cancelled
    status: Mapped[str] = mapped_column(String(16), default="fetching")
    mode: Mapped[str] = mapped_column(String(16), default="economy")  # economy/full
    account: Mapped[str | None] = mapped_column(String(256))  # login or profile shown to the user
    connection_id: Mapped[int | None] = mapped_column(
        ForeignKey("integration_connections.id", ondelete="SET NULL"), index=True)
    keep_token: Mapped[bool] = mapped_column(Boolean, default=False)  # kept after the import for «Обновить»
    auth_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # sign-in in progress (device code)
    options_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # download_albums...
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class ImportCollection(Base):
    """«Мне нравится», a playlist, liked albums / artists, dislikes of an import."""

    __tablename__ = "import_collections"

    id: Mapped[int] = mapped_column(primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("imports.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # likes/playlist/albums/artists/dislikes
    external_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(512))
    position: Mapped[int] = mapped_column(Integer, default=0)
    selected: Mapped[bool] = mapped_column(Boolean, default=True)
    cover_url: Mapped[str | None] = mapped_column(String(1024))
    # a playlist of the service: the Hub's playlist made of it, and the track ids it has already been given
    playlist_id: Mapped[int | None] = mapped_column(ForeignKey("playlists.id", ondelete="SET NULL"), index=True)
    given: Mapped[list[Any]] = mapped_column(JSONB, default=list)


class ImportItem(Base):
    """A track (or an album / artist) of an import collection, in the service's order."""

    __tablename__ = "import_items"
    __table_args__ = (Index("ix_import_items_ref", "ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("imports.id", ondelete="CASCADE"), index=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("import_collections.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    external_id: Mapped[str] = mapped_column(String(128))
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # artist, title, album, duration_s...
    ref: Mapped[str | None] = mapped_column(String(64))  # catalog track / album / artist
    match: Mapped[str | None] = mapped_column(String(16))  # owned/exact/probable/not_found
    score: Mapped[float | None] = mapped_column(Float)
    # pending/waiting/queued/done/failed/not_found/skipped
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), index=True)
    download_item_id: Mapped[int | None] = mapped_column(ForeignKey("download_items.id", ondelete="SET NULL"),
                                                         index=True)


class SourceMap(Base):
    """What an id of a music service turned out to be in the catalog: shared by every import of every user."""

    __tablename__ = "source_map"

    source: Mapped[str] = mapped_column(String(16), primary_key=True)  # yandex
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # track/album/artist
    external_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    ref: Mapped[str | None] = mapped_column(String(64))
    match: Mapped[str] = mapped_column(String(16))  # exact/probable/not_found
    score: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class PlayEvent(Base):
    """One listening event of a user: start/skip/finish of a track, ♥, «Не нравится». From the app,
    the PWA's own player, or Navidrome's scrobble history (`client` "navidrome")."""

    __tablename__ = "play_events"
    __table_args__ = (
        UniqueConstraint("user_id", "event_id", name="uq_play_events_user_event"),
        Index("ix_play_events_user_ts", "user_id", "ts"),
        Index("ix_play_events_song", "nd_song_id"),
        Index("ix_play_events_user_target_ts", "user_id", "target_type", "ts", "id"),
        Index("ix_play_events_playback", "user_id", "device_id", "playback_id"),
        Index("ix_play_events_user_launch", "user_id", "launch_id"),
        Index("ix_play_events_track", "track_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    event_id: Mapped[str] = mapped_column(String(64))  # the client's id: a resent event is not stored twice
    ts: Mapped[datetime] = mapped_column(DateTime)  # UTC
    kind: Mapped[str] = mapped_column(String(16))  # start/skip/finish/like/unlike/dislike/undislike
    ref: Mapped[str | None] = mapped_column(String(64))  # catalog track
    nd_song_id: Mapped[str | None] = mapped_column(String(64))  # Navidrome song
    # the Hub's track the event is about (`app.plays.attach_tracks`): `ref` and `nd_song_id` are what the client
    # called it then — a song's id changes with its file, the track stays. None: a catalog track the Hub never kept
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    target_type: Mapped[str] = mapped_column(String(16), default="track", server_default="track")
    nd_album_id: Mapped[str | None] = mapped_column(String(64), index=True)
    nd_artist_id: Mapped[str | None] = mapped_column(String(64), index=True)
    target_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    reverts_event_id: Mapped[str | None] = mapped_column(String(64))
    mirror_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    playback_id: Mapped[str | None] = mapped_column(String(64))
    device_id: Mapped[str | None] = mapped_column(String(64))
    listened_ms: Mapped[int | None] = mapped_column()
    track_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    superseded_scrobble: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    position_s: Mapped[float | None] = mapped_column(Float)
    duration_s: Mapped[float | None] = mapped_column(Float)
    context: Mapped[str | None] = mapped_column(String(128))  # mix:<id>, wave:<session>, album, playlist, search...
    # the page the list was started on ("/playlist/12"), when the player says it: «История» names the list by it
    page: Mapped[str | None] = mapped_column(String(128))
    client: Mapped[str] = mapped_column(String(32))  # app/<version>, pwa, navidrome
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # analytics: every event of one launched list shares `launch_id` ("wave:<sid>" for a wave);
    # `launch_origin` — where it was launched. The taste profile never reads them.
    launch_id: Mapped[str | None] = mapped_column(String(64))
    launch_origin: Mapped[str | None] = mapped_column(String(32))


class FavoriteSubject(Base):
    """Verified aliases and metadata, never the user's favorite state."""

    __tablename__ = "favorite_subjects"
    __table_args__ = (UniqueConstraint("target_type", "canonical_key", name="uq_favorite_subject_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    target_type: Mapped[str] = mapped_column(String(16))
    canonical_key: Mapped[str] = mapped_column(String(128))
    ref: Mapped[str | None] = mapped_column(String(64), index=True)
    nd_id: Mapped[str | None] = mapped_column(String(64), index=True)
    aliases: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    enriched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Dislike(Base):
    """«Не нравится»: a track (`ref` and/or `nd_song_id`) or an artist (`artist_ref`) the user doesn't want to hear."""

    __tablename__ = "dislikes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    ref: Mapped[str | None] = mapped_column(String(64))
    nd_song_id: Mapped[str | None] = mapped_column(String(64))
    artist_ref: Mapped[str | None] = mapped_column(String(64))
    artist: Mapped[str | None] = mapped_column(String(512))  # for showing the list
    title: Mapped[str | None] = mapped_column(String(512))
    source: Mapped[str] = mapped_column(String(16))  # app/pwa/yandex_import
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NavidromeSync(Base):
    """How far the Hub has read a user's Navidrome scrobble history (`app.plays.import_scrobbles`)."""

    __tablename__ = "navidrome_sync"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    last_scrobble_id: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    favorites_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    favorites_bootstrapped_at: Mapped[datetime | None] = mapped_column(DateTime)



class MixSettings(Base):
    """A user's «Микс дня» settings: mode, the hour of the build, the playlist, onboarding artists."""

    __tablename__ = "mix_settings"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), default="normal")  # normal/favorites/discover
    mix_hour: Mapped[int] = mapped_column(Integer, default=5)  # local time (`Settings.timezone`)
    nd_playlist_id: Mapped[str | None] = mapped_column(String(64))  # «Микс дня» in Navidrome: one id for good
    # onboarding: [{ref, name}] the user picked on «Что вы слушаете?» (a new user without history)
    artists_json: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    last_build_on: Mapped[date | None] = mapped_column(Date)  # local date of the last scheduled build attempt
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Mix(Base):
    """One «Микс дня» of a user: lives until the next one. `kind` "weekly": an issue of «Открытия
    недели» kept the same way — its tracks downloaded quietly, its playlist in Navidrome, the unheard ones gone with
    the next issue."""

    __tablename__ = "mixes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    title: Mapped[str] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(16), default="daily", server_default="daily")  # daily/weekly
    nd_playlist_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")  # active/closed
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("download_batches.id", ondelete="SET NULL"), index=True)
    stats_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # generators, timings (the report)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)


class ForYouList(Base):
    """A list of «Для вас» as a playlist of Navidrome (`app/for_you.py`): one per user and list — "weekly" or a kind
    of `app.stats.AUTO`. `songs_json`: the songs it was last given."""

    __tablename__ = "for_you_lists"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    nd_playlist_id: Mapped[str | None] = mapped_column(String(64))
    songs_json: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class MixItem(Base):
    """A song of a mix: one of the 50 (`state` "active") or the reserve that replaces one that did not download."""

    __tablename__ = "mix_items"
    __table_args__ = (Index("ix_mix_items_mix", "mix_id", "state", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    mix_id: Mapped[int] = mapped_column(ForeignKey("mixes.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)  # order in the mix; the reserve after the 50, best first
    state: Mapped[str] = mapped_column(String(16), default="active")  # active/reserve/failed
    familiar: Mapped[bool] = mapped_column(Boolean, default=False)
    ref: Mapped[str | None] = mapped_column(String(64), index=True)  # catalog track
    nd_song_id: Mapped[str | None] = mapped_column(String(64), index=True)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), index=True)
    generator: Mapped[str] = mapped_column(String(32))  # the strongest one: favorites/stash/ytm_radio/...
    score: Mapped[float] = mapped_column(Float, default=0)
    # the catalog track (`CatalogTrack`) and what scored it: generators, sim, popularity
    features_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    downloaded_for_mix: Mapped[bool] = mapped_column(Boolean, default=False)
    download_item_id: Mapped[int | None] = mapped_column(ForeignKey("download_items.id", ondelete="SET NULL"),
                                                         index=True)


class WaveSession(Base):
    """One «Моя волна» of a user: the endless stream the Hub picks 5 tracks at a time. `state_json` —
    the pool of candidates, what was handed out and played, the session's skips and likes (`app.mixes.wave`)."""

    __tablename__ = "wave_sessions"
    __table_args__ = (Index("ix_wave_sessions_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    mode: Mapped[str] = mapped_column(String(16), default="normal")  # normal/favorites/discover, as a mix's
    seed_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # {ref|nd_song_id|artist_ref, title}: «по треку»
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("download_batches.id", ondelete="SET NULL"), index=True)
    state_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # analytics: where the wave was started, by what client, the raw request; a session the
    # app made again after a 404 names the old one (`origin` "restart"). Never read by the wave itself.
    origin: Mapped[str | None] = mapped_column(String(32))
    client: Mapped[str | None] = mapped_column(String(32))
    restart_of: Mapped[str | None] = mapped_column(String(32))
    taste_model: Mapped[str | None] = mapped_column(String(8))
    request_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    next_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # an old session's heavy state (pool, queue, played) was replaced by a summary: the row itself is kept
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime)


class WaveItem(Base):
    """A track a wave handed out, once per session: analytics only, the wave never reads it."""

    __tablename__ = "wave_items"
    __table_args__ = (UniqueConstraint("session_id", "ref", name="uq_wave_items_session_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("wave_sessions.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    first_handed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_handed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    handed_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    position: Mapped[int] = mapped_column(Integer)  # the order of first hand-outs in the session, from 0
    ref: Mapped[str] = mapped_column(String(64))
    nd_song_id: Mapped[str | None] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(64))  # the vector key (nd:<song> or the ref)
    artist: Mapped[str] = mapped_column(String(256), default="", server_default="")
    title: Mapped[str] = mapped_column(String(256), default="", server_default="")
    generator: Mapped[str] = mapped_column(String(32))  # `wave.top_generator`
    gens: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # generator -> best position in its list
    familiar: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    score: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    sim: Mapped[float | None] = mapped_column(Float)
    value: Mapped[float | None] = mapped_column(Float)  # `wave.value` the pick ranked it by (none: the seed)


class SmartSession(Base):
    """One run of the smart shuffle of a playlist or of «Любимое»: the order of the own songs
    and the recommendations the Hub put between them. `state_json` — what the session needs to go on after a
    restart (`app.mixes.smart`); the rest is for the analytics."""

    __tablename__ = "smart_sessions"
    __table_args__ = (Index("ix_smart_sessions_user_context", "user_id", "context", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    context: Mapped[str] = mapped_column(String(80))  # "liked" or "playlist:<Navidrome id>"
    title: Mapped[str | None] = mapped_column(String(256))  # the playlist's name as the client sent it
    own_count: Mapped[int] = mapped_column(Integer, default=0)
    per_rec: Mapped[int] = mapped_column(Integer, default=3)  # own songs per recommendation
    first_id: Mapped[str | None] = mapped_column(String(80))  # the song it started from (tapped or playing)
    taste_model: Mapped[str | None] = mapped_column(String(8))
    origin: Mapped[str | None] = mapped_column(String(32))
    client: Mapped[str | None] = mapped_column(String(32))
    next_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    state_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class SmartItem(Base):
    """A recommendation a smart shuffle handed out, once per session (analytics; `state` follows the user)."""

    __tablename__ = "smart_items"
    __table_args__ = (UniqueConstraint("session_id", "ref", name="uq_smart_items_session_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("smart_sessions.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    handed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    position: Mapped[int] = mapped_column(Integer)  # the order of hand-outs in the session, from 0
    slot: Mapped[int] = mapped_column(Integer)  # which recommendation place of the list it took
    ref: Mapped[str] = mapped_column(String(64))
    nd_song_id: Mapped[str | None] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    artist: Mapped[str] = mapped_column(String(256), default="", server_default="")
    title: Mapped[str] = mapped_column(String(256), default="", server_default="")
    generator: Mapped[str] = mapped_column(String(32))
    gens: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    familiar: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    score: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    sim: Mapped[float | None] = mapped_column(Float)  # closeness by sound to the playlist's center
    value: Mapped[float | None] = mapped_column(Float)
    state: Mapped[str] = mapped_column(String(12), default="handed", server_default="handed")  # handed/added/hidden


class SmartHidden(Base):
    """«Не рекомендовать в этом плейлисте»: a track the user hid from the recommendations of one context. Not the
    global «Не нравится» (`Dislike`): the track stays everywhere else."""

    __tablename__ = "smart_hidden"
    __table_args__ = (UniqueConstraint("user_id", "context", "fingerprint", name="uq_smart_hidden"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    context: Mapped[str] = mapped_column(String(80))
    fingerprint: Mapped[str] = mapped_column(String(1024))
    ref: Mapped[str | None] = mapped_column(String(64))
    nd_song_id: Mapped[str | None] = mapped_column(String(64))
    artist: Mapped[str] = mapped_column(String(256), default="", server_default="")
    title: Mapped[str] = mapped_column(String(256), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Lyrics(Base):
    """Selected lyrics and their search projection for the player, tags and Subsonic."""

    __tablename__ = "lyrics"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    variant_id: Mapped[int | None] = mapped_column(ForeignKey("lyrics_variants.id", ondelete="SET NULL"), index=True)
    kind: Mapped[LyricsKind] = mapped_column(String(8), index=True)
    source: Mapped[str | None] = mapped_column(String(16))  # file/lrclib/netease/ovh
    # [{"t": ms, "text": str, "end"?: ms, "words"?: [{"t": ms, "text": str}]}] — a timed text
    lines_json: Mapped[list[Any] | None] = mapped_column(JSONB)
    plain: Mapped[str | None] = mapped_column(Text)  # a text without timings
    search_text: Mapped[str | None] = mapped_column(Text)  # the whole text, case-folded: the search inside lyrics
    offset_ms: Mapped[int] = mapped_column(Integer, default=0)  # the user's shift of the timings
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)  # chosen by hand: the search leaves it alone
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LyricsVariant(Base):
    """An immutable source snapshot or a text derived from another snapshot."""

    __tablename__ = "lyrics_variants"
    __table_args__ = (UniqueConstraint("track_id", "source", "digest", name="uq_lyrics_variant_content"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(16))
    kind: Mapped[LyricsKind] = mapped_column(String(8))
    digest: Mapped[str] = mapped_column(String(64))
    lines_json: Mapped[list[Any] | None] = mapped_column(JSONB)
    plain: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("lyrics_variants.id", ondelete="SET NULL"), index=True)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LyricsSourceRead(Base):
    """The latest lookup of a source for the recording's current identifiers."""

    __tablename__ = "lyrics_source_reads"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    query_key: Mapped[str] = mapped_column(String(64))
    variant_id: Mapped[int | None] = mapped_column(ForeignKey("lyrics_variants.id", ondelete="SET NULL"), index=True)
    status: Mapped[LyricsReadStatus] = mapped_column(String(12))
    checked_at: Mapped[datetime] = mapped_column(DateTime)


class TrackCatalogRef(Base):
    """A confirmed external catalog record belonging to one Hub track."""

    __tablename__ = "track_catalog_refs"

    ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)


class TrackLink(Base):
    """A library track's id on a music service (app/links.py): what «Поделиться ссылкой» is made of."""

    __tablename__ = "track_links"
    __table_args__ = (Index("ix_track_links_external", "service", "external_id"),)

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    service: Mapped[str] = mapped_column(String(16), primary_key=True)  # spotify/yandex/ytm
    external_id: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TelegramAccount(Base):
    """A private chat paired with a Hub account using a single-use Start link."""

    __tablename__ = "telegram_accounts"
    __table_args__ = (UniqueConstraint("bot_id", "telegram_id", name="uq_telegram_accounts_identity"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    bot_id: Mapped[str] = mapped_column(String(32))
    telegram_id: Mapped[str | None] = mapped_column(String(32))
    name: Mapped[str | None] = mapped_column(String(128))
    link_digest: Mapped[str | None] = mapped_column(String(64), unique=True)
    link_expires_at: Mapped[datetime | None] = mapped_column(DateTime)


class TelegramGroup(Base):
    """A chat where the shared bot was made an administrator."""

    __tablename__ = "telegram_groups"
    __table_args__ = (UniqueConstraint("bot_id", "chat_id", name="uq_telegram_groups_chat"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    bot_id: Mapped[str] = mapped_column(String(32))
    chat_id: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16))  # group/supergroup/channel
    title: Mapped[str] = mapped_column(String(256))
    photo: Mapped[bytes | None] = mapped_column(LargeBinary)  # the chat's small picture (a JPEG)
    photo_key: Mapped[str | None] = mapped_column(String(64))


class LyricsTranslation(Base):
    """A translation keyed by the recording, its exact ordered text, and the target language."""

    __tablename__ = "lyrics_translations"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    lang: Mapped[str] = mapped_column(String(8), primary_key=True)  # ru/en/...
    source_sig: Mapped[str] = mapped_column(String(40), primary_key=True)
    provider: Mapped[str | None] = mapped_column(String(16))  # llm/google/mymemory
    lines_json: Mapped[list[Any] | None] = mapped_column(JSONB)  # line for line with the text it was made of
    edited_json: Mapped[list[Any] | None] = mapped_column(JSONB)  # the lines a listener corrected by hand
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrackCover(Base):
    """A track's own cover (app/library/edits.py): a square JPEG, in its file too."""

    __tablename__ = "track_covers"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    image: Mapped[bytes] = mapped_column(LargeBinary)


class CoverVariant(Base):
    """A picture an album or a track has been met with (`app/library/covers_kept.py`): of a catalog's release of it,
    of its file, found, or uploaded. One picture is one variant however many places gave it — the best of them is
    kept (`same_picture`); the main one (★) is the album's cover, or the track's own (a track with none shows its
    album's). The image lies on the Hub's disk (`data/covers/variants/<sha>.jpg`)."""

    __tablename__ = "cover_variants"
    __table_args__ = (UniqueConstraint("subject_type", "subject_id", "sha", name="uq_cover_variant"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_type: Mapped[str] = mapped_column(String(8))  # album / track
    subject_id: Mapped[int] = mapped_column(Integer)
    sha: Mapped[str] = mapped_column(String(64))  # of the image kept
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    size: Mapped[int] = mapped_column(Integer)  # bytes
    pixels: Mapped[bytes] = mapped_column(LargeBinary)  # 16×16, as pictures are compared
    # where it was met: [{"source": "spotify", "release": "Hello (Single)"}, …] — the places of one picture
    sources: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    main: Mapped[bool] = mapped_column(Boolean, default=False)
    added_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Edit(Base):
    """A change a listener made to a track or an album (app/library/edits.py): who, when, and `changes_json`
    {field: [what it was, what it is]}. The last one is shown beside the name; any can be read back."""

    __tablename__ = "edits"
    __table_args__ = (Index("ix_edits_target", "target_type", "target_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    target_type: Mapped[str] = mapped_column(String(8))  # track / album
    target_id: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    changes_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistBanner(Base):
    """The wide picture over an artist's page (app/catalog/banners.py): kept on the Hub. No `image`: there is none —
    looked for again some time after `checked_at`."""

    __tablename__ = "artist_banners"

    artist_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    image: Mapped[bytes | None] = mapped_column(LargeBinary)  # a JPEG
    key: Mapped[str | None] = mapped_column(String(16))  # changes with the picture, for the caches of a page
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrashedTrack(Base):
    """A deleted track, while its file is kept in the trash (app/library/trash.py): what it was — the track, its
    files and where they went, the places it had in playlists, its tags — to bring it back as it was."""

    __tablename__ = "trashed_tracks"

    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(Integer)  # the id it had: it gets it back while nothing has taken it
    title: Mapped[str] = mapped_column(String(512))
    artist: Mapped[str] = mapped_column(String(512))
    album: Mapped[str | None] = mapped_column(String(512))
    data_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    cover: Mapped[bytes | None] = mapped_column(LargeBinary)  # its own cover, if it had one
    deleted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    deleted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ForYouSeen(Base):
    """The issue of a list of «Для вас» the user opened last (app/api/for_you.py): a newer one is «новый»."""

    __tablename__ = "for_you_seen"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # mix / weekly
    issue: Mapped[str] = mapped_column(String(32))


class PlaylistCover(Base):
    """A picture the user gave a playlist (app/api/playlists.py): shown instead of the one Navidrome makes."""

    __tablename__ = "playlist_covers"

    playlist_id: Mapped[int] = mapped_column(ForeignKey("playlists.id", ondelete="CASCADE"), primary_key=True)
    image: Mapped[bytes] = mapped_column(LargeBinary)  # a square JPEG
    key: Mapped[str] = mapped_column(String(16))  # changes with the picture: the page's cache follows it
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Tag(Base):
    """A tag tracks are filtered by (app/tags.py). `group`: lang / genre — everyone's, set by the Hub itself; own —
    a user's (`user_id`), set by hand."""

    __tablename__ = "tags"
    __table_args__ = (Index("ix_tags_group_user", "group", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group: Mapped[TagGroup] = mapped_column(String(8))
    name: Mapped[str] = mapped_column(String(64))
    code: Mapped[str | None] = mapped_column(String(16))  # of a language (ja, en...), «instrumental»
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrackTag(Base):
    """A tag on a track. `auto`: the Hub set it (and takes it off when it no longer holds)."""

    __tablename__ = "track_tags"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True)
    auto: Mapped[bool] = mapped_column(Boolean, default=False)


class TagRemoved(Base):
    """A tag the Hub would set by itself, taken off this track by hand: it is not set again."""

    __tablename__ = "tags_removed"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True)


class TagSelection(Base):
    """«Подборка по тегам»: a saved filter — where to look (`scope`: liked / playlist:<id> / library) and which tags
    are wanted or left out. It holds no tracks: the list is made anew every time it is opened."""

    __tablename__ = "tag_selections"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    scope: Mapped[str] = mapped_column(String(80))
    filter_json: Mapped[dict[str, TagMark]] = mapped_column(JSONB, default=dict)  # tag id / "untagged" -> its mark
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ListenHistory(Base):
    """A listen brought in from another service's history («Статистика», app/stats.py): Spotify's «Extended streaming
    history». It is only counted — mixes and the taste profile never read it. `key` names the track: "sp:<id>" or
    "t:<artist|title>"; which library track it is, is told anew every time (a track downloaded later is found)."""

    __tablename__ = "listen_history"
    __table_args__ = (
        UniqueConstraint("user_id", "ts", "key", name="uq_listen_history"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime)  # UTC, when the listen ended
    ms: Mapped[int] = mapped_column(Integer)  # listened
    key: Mapped[str] = mapped_column(String(200))
    spotify_id: Mapped[str | None] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(512))
    artist: Mapped[str] = mapped_column(String(512))
    album: Mapped[str | None] = mapped_column(String(512))
    source: Mapped[str] = mapped_column(String(16), default="spotify")


class Playlist(Base):
    """A playlist (ARCHITECTURE.md): the Hub's own, with tracks that may have no file yet. `kind`: "liked" —
    «Любимое», one per user; "user" — made by hand or by an import. What third-party apps see of it is a mirror in
    Navidrome (`nd_playlist_id`); `mirrored` — the songs the mirror was last given."""

    __tablename__ = "playlists"
    __table_args__ = (
        Index("ix_playlists_user", "user_id", "kind"),
        # «Любимое» and «Микс дня» are one per user: two requests at once cannot make two
        Index("uq_playlists_one_of_a_kind", "user_id", "kind", unique=True, postgresql_where=text("kind IN ('liked', 'mix')")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8), default="user")
    name: Mapped[str] = mapped_column(String(200))
    nd_playlist_id: Mapped[str | None] = mapped_column(String(64), index=True)
    mirrored: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    nd_cover: Mapped[str | None] = mapped_column(String(128))  # the picture Navidrome makes of the mirror's albums
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # «Любимое»: what it was last made from (`favorites_liked.project_liked`): the same inputs make the same list
    projected_from: Mapped[str | None] = mapped_column(String(64))


class PlaylistItem(Base):
    """A track's place in a playlist — one at most: a playlist holds a track once (two tracks found to be one song
    are one place: `library.tracks.merge_into`)."""

    __tablename__ = "playlist_items"
    __table_args__ = (Index("ix_playlist_items_order", "playlist_id", "position"),
                      UniqueConstraint("playlist_id", "track_id", name="uq_playlist_items_track"))

    id: Mapped[int] = mapped_column(primary_key=True)
    playlist_id: Mapped[int] = mapped_column(ForeignKey("playlists.id", ondelete="CASCADE"))
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PlaybackQueueItem(Base):
    __tablename__ = "playback_queue_items"
    __table_args__ = (
        Index("ix_playback_queue_pending", "user_id", "finished_at", "position", "id"),
        UniqueConstraint("user_id", "source_key", name="uq_playback_queue_source"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)
    track: Mapped[dict[str, Any]] = mapped_column(JSONB)
    source_key: Mapped[str | None] = mapped_column(String(64))
    position: Mapped[int | None] = mapped_column(Integer)
    claim: Mapped[str | None] = mapped_column(String(64))
    claim_until: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class DiscoveryIssue(Base):
    """One week's «Открытия недели» (app/mixes/discover.py): catalog tracks of artists the user has not heard.
    Issues are kept — an old week can be opened again; a track that was in one is not picked for another."""

    __tablename__ = "discovery_issues"
    __table_args__ = (UniqueConstraint("user_id", "week", name="uq_discovery_issues"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    week: Mapped[date] = mapped_column(Date)  # the Monday it is of, in the users' local time
    tracks_json: Mapped[list[Any]] = mapped_column(JSONB, default=list)  # CatalogTrack dumps, in order
    stats_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistRelease(Base):
    """A release of an artist the user follows (♥ on the artist's page) — the «Релизы» feed, app/releases.py."""

    __tablename__ = "artist_releases"
    __table_args__ = (
        UniqueConstraint("user_id", "album_ref", name="uq_artist_releases"),
        Index("ix_artist_releases_user_date", "user_id", "release_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    artist_ref: Mapped[str] = mapped_column(String(64))  # the followed artist it was found at
    artist: Mapped[str] = mapped_column(String(512))
    album_ref: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(512))
    record_type: Mapped[str] = mapped_column(String(16), default="album")  # album | single | ep | compilation
    release_date: Mapped[date] = mapped_column(Date)
    cover_url: Mapped[str | None] = mapped_column(String(512))
    nb_tracks: Mapped[int | None] = mapped_column(Integer)
    found_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    seen_at: Mapped[datetime | None] = mapped_column(DateTime)  # the user has opened the feed since
    # its tracks as the catalog gave them (`CatalogTrack`); None: not asked for yet
    tracks_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))


class ArtistReleaseExclusion(Base):
    """A release the catalog files under an artist that is a namesake's (app/catalog/namesakes.py): for the whole
    server. What it was is kept with it, to show it where it can be brought back."""

    __tablename__ = "artist_release_exclusions"
    __table_args__ = (UniqueConstraint("artist_ref", "album_ref", name="uq_artist_release_exclusions"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    artist_ref: Mapped[str] = mapped_column(String(64))
    artist: Mapped[str] = mapped_column(String(512))
    album_ref: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(512))
    record_type: Mapped[str | None] = mapped_column(String(16))
    year: Mapped[int | None] = mapped_column(Integer)
    cover_url: Mapped[str | None] = mapped_column(String(512))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistReleaseCheck(Base):
    """When the releases of a followed artist were last looked up."""

    __tablename__ = "artist_release_checks"
    __table_args__ = (UniqueConstraint("user_id", "artist_ref", name="uq_artist_release_checks"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    artist_ref: Mapped[str] = mapped_column(String(64))
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # the latest thing they released, however long ago: «Подписки» says it beside the artist
    last_release_date: Mapped[date | None] = mapped_column(Date)
    last_release_title: Mapped[str | None] = mapped_column(String(512))
    picture_url: Mapped[str | None] = mapped_column(String(512))  # the artist's photo, as the catalog gave it


class TidyRun(Base):
    """One look-through of «Наведение порядка» (app/tidy/scan.py): when, what it found, what it did by itself
    (`app/tidy/autopilot.py`). What it did is taken back as one (its proposals, `TidyProposal.run_id`)."""

    __tablename__ = "tidy_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    found: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)


class TidyProposal(Base):
    """A change «Наведение порядка» offers (app/tidy): to put a name right, to join two tracks as versions, two
    artists as one, to drop a file twice there or the lines of a text that are not the song. A sure one is done by
    the look-through itself where «Доверие» lets it (`auto`, `run_id`: which look-through); the rest wait for
    somebody to accept them. An accepted one can be taken back (`undo_json`: what it takes).

    `key` is the question itself — the kind, the subject and what it is and would be: one asked and answered (even
    «нет») is not asked again, and a subject that has changed since is a new question."""

    __tablename__ = "tidy_proposals"
    __table_args__ = (Index("ix_tidy_proposals_open", "section", "state"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(128), unique=True)
    kind: Mapped[TidyKind] = mapped_column(String(16))  # app.tidy.kinds
    section: Mapped[TidySection] = mapped_column(String(16))
    subject_type: Mapped[TidySubjectType] = mapped_column(String(8))
    subject_id: Mapped[int] = mapped_column(Integer, index=True)
    was_json: Mapped[dict[str, Any]] = mapped_column(JSONB)  # what the subject is: a proposal holds while it still is
    to_json: Mapped[dict[str, Any]] = mapped_column(JSONB)  # what it would be
    show_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # what a page shows of it
    by: Mapped[str] = mapped_column(String(8))  # rule / ai
    sure: Mapped[bool] = mapped_column(Boolean, default=True)
    why: Mapped[str] = mapped_column(String(300), default="")
    state: Mapped[TidyState] = mapped_column(String(10), default="open")
    undo_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    auto: Mapped[bool] = mapped_column(Boolean, default=False)  # done by the look-through itself, nobody asked
    run_id: Mapped[int | None] = mapped_column(ForeignKey("tidy_runs.id", ondelete="SET NULL"), index=True)
    # whose question it is: one of the library, everybody's (None), or one of a listener's own (a match of their
    # transfer to look over, «import_match»): shown to them alone
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class TidyAsked(Base):
    """A question the AI of «Наведение порядка» has answered with «nothing to do»: not paid for again. `key` — the
    kind and what was asked, hashed; a subject that changes is a new question."""

    __tablename__ = "tidy_asked"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BackupFile(Base):
    """A file of the library kept in the backups on Google Drive (app/backup): an uploaded track (`upload:<file
    uid>`) or an album's cover set by hand (`cover:<album uid>`). `stamp` — what it was when sent (size and time):
    changed, it is sent again. `gone_at` — no longer in the library; kept as long as the trash keeps things, so that
    an older copy of the database still finds it."""

    __tablename__ = "backup_files"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    drive_id: Mapped[str] = mapped_column(String(128))
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    stamp: Mapped[str] = mapped_column(String(64))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    gone_at: Mapped[datetime | None] = mapped_column(DateTime)


class AppSetting(Base):
    """A setting of the whole server that the admin changes in the app (the order of lyrics sources)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class Artist(Base):
    """An artist as the Hub knows them (app/library/artists.py): the one name the library is written in."""

    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    discography_refresh_after: Mapped[datetime | None] = mapped_column(DateTime)
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("artists.id", deferrable=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistName(Base):
    """A spelling an artist is known by: whose a bare name is, where nothing but the name says who made the music.
    `key`: the spelling without the letters' case, one artist's only. `source`: where it came from (catalog /
    library / manual)."""

    __tablename__ = "artist_names"

    id: Mapped[int] = mapped_column(primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    key: Mapped[str] = mapped_column(String(300), unique=True)
    source: Mapped[str] = mapped_column(String(16), default="library")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistProfileCheck(Base):
    """How many releases of its own a catalog's record of an artist has, as last looked (`app/catalog/profiles.py`):
    none — an empty page («BONES» on Spotify with no music) that the search does not show among the artists."""

    __tablename__ = "artist_profile_checks"

    ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    releases: Mapped[int] = mapped_column(Integer)
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # how many lookings in a row found it empty: an empty one is looked at again ever later (`profiles.AGAIN_DAYS`)
    empty_streak: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class HiddenArtistProfile(Base):
    """A catalog's record of an artist hidden from the search by hand, for the whole server (a namesake with some
    music nobody here wants to see): shown by «Показать скрытые», brought back in «Скрытое»."""

    __tablename__ = "hidden_artist_profiles"

    ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(512))
    picture_url: Mapped[str | None] = mapped_column(String(1024))
    hidden_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    hidden_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistRef(Base):
    """A catalog's own record of an artist ("dz:8874422"), and who that is here. An artist may have several."""

    __tablename__ = "artist_refs"

    ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    page_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    tied_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrackArtist(Base):
    """Who a track is by, in the order of its credits: the line in `Track.artist` is these artists' names."""

    __tablename__ = "track_artists"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)


class AlbumArtist(Base):
    """Whose an album is, as `TrackArtist` says of a track."""

    __tablename__ = "album_artists"

    album_id: Mapped[int] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)


class ArtistLook(Base):
    """How an artist is shown, as the listeners chose (app/library/looks.py): the round photo and the wide picture
    over their page. `*_choice` None: as by itself. The pictures chosen are kept here (JPEG)."""

    __tablename__ = "artist_looks"

    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    photo_choice: Mapped[str | None] = mapped_column(String(80))  # profile:<ref> / album / own
    photo_image: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)  # a picture of one's own (kept though another is chosen)
    photo_key: Mapped[str | None] = mapped_column(String(16))
    banner_choice: Mapped[str | None] = mapped_column(String(320))  # name:<spelling> / none / own
    banner_image: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    banner_key: Mapped[str | None] = mapped_column(String(16))
    by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistLink(Base):
    """Two artists that are projects of one person: each is named on the other's page. `low_id` < `high_id`."""

    __tablename__ = "artist_links"

    low_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    high_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True, index=True)


class ArtistApart(Base):
    """Two artists a listener said are not one («это другой»): not offered to be joined again."""

    __tablename__ = "artist_apart"

    low_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    high_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True, index=True)


class TrackApart(Base):
    """Two tracks a listener said are two recordings, not one («Разные»: of a pair alike by the sound, of a double):
    not offered to be joined again, whichever of the two would stay."""

    __tablename__ = "track_apart"

    low_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    high_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True, index=True)


class TrackIsrc(Base):
    """Another recording code a track is known by, beside its own (`Track.isrc`, the one its file is tagged with): of
    a copy joined with it, of a catalog's record of it. A code is one recording's: one code under two tracks makes
    them a double."""

    __tablename__ = "track_isrcs"

    isrc: Mapped[str] = mapped_column(String(16), primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)


class TrackName(Base):
    """Another name a track is known by — the search reads them. `source`: renamed (the name it had) / file (what
    its file called it) / manual."""

    __tablename__ = "track_names"
    __table_args__ = (UniqueConstraint("track_id", "key", name="uq_track_names"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(512))
    key: Mapped[str] = mapped_column(String(512))
    source: Mapped[str] = mapped_column(String(16), default="manual")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Song(Base):
    """A song that several tracks are recordings of (app/library/versions.py). `preferred_track_id`: the version a
    list that shows the song once shows — said by hand, for everyone."""

    __tablename__ = "songs"

    id: Mapped[int] = mapped_column(primary_key=True)
    preferred_track_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SongTrack(Base):
    """A track that is a version of a song, and a word for what it is («старая версия», «Deluxe»). A track is a
    version of one song at most; one that is nobody's version has no row."""

    __tablename__ = "song_tracks"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    song_id: Mapped[int] = mapped_column(ForeignKey("songs.id", ondelete="CASCADE"), index=True)
    label: Mapped[str | None] = mapped_column(String(64))
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RelayMessage(Base):
    """A message too long for a NOTIFY, waiting for the other Hub process (`app.relay`, which reads and prunes it in
    SQL by the server's clock: hence the one time kept with its zone)."""

    __tablename__ = "relay_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
