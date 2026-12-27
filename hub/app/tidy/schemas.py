"""«Наведение порядка»: what it found and how each proposal is shown, its progress, trust and runs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from app.catalog.models import CatalogCorrectionOut, Source
from app.catalog.schemas import ServiceLinkOut
from app.models.tidy import TidyKind, TidySection, TidyState, TidySubjectType
from app.schema import Schema

Tab = Literal["artists", "albums", "tracks", "lyrics"]  # `kind_common.TABS`: what a question is about


class TidyFixOut(Schema):
    id: str  # `kind_common.FIXES`: what is to be done
    title: str
    count: int
    sure: int = 0


class TidySectionOut(Schema):
    """A tab of the page: what the questions are about, and what is to be done of it (`fixes`)."""
    id: Tab
    title: str
    count: int  # waiting for an answer
    sure: int = 0  # of them, the ones a rule or a sure AI found
    fixes: list[TidyFixOut] = []


class TidyAiOut(Schema):
    state: Literal["ok", "limit", "off"]  # off: no AI set up, or no allowance
    spent_usd: float
    limit_usd: float


class TidyAreaDoneOut(Schema):
    id: str  # an area of «Доверие» (`areas.AREAS`)
    title: str
    count: int


class TidyProgressOut(Schema):
    """How far the look-through going on has got (`app.tidy.progress`)."""
    run_id: int
    started_at: datetime
    step: int  # of `steps`, from 1
    steps: int
    key: str
    title: str
    step_started_at: datetime | None = None
    done: int  # of the step
    total: int | None = None  # None: not known
    did: list[TidyAreaDoneOut]  # done by itself so far, by area of «Доверие»


class AudioIntelStatusOut(Schema):
    """Live background progress of GPU audio intelligence (vocal/Whisper, moods, BPM/Key)."""
    enabled: bool = False
    state: Literal["working", "paused_gpu", "idle", "done", "off"] = "off"
    note: str | None = None
    current_artist: str | None = None
    current_title: str | None = None
    total_files: int = 0
    vocal_done: int = 0
    moods_done: int = 0
    bpm_done: int = 0
    aligned_count: int = 0
    whisper_count: int = 0
    instrumental_count: int = 0
    wrong_lyrics_open: int = 0
    censored_audio_open: int = 0
    truncated_audio_open: int = 0
    rate_per_hour: float | None = None
    eta_minutes: int | None = None
    last_at: datetime | None = None


class TidyOverviewOut(Schema):
    checked_at: datetime | None = None
    running: bool
    can_scan: bool
    ai: TidyAiOut
    sections: list[TidySectionOut]
    total: int  # waiting for an answer
    done_week: int  # done by itself in the last seven days
    done_areas: list[TidyAreaDoneOut]  # of them, by area
    progress: TidyProgressOut | None = None  # while a look-through goes
    reading_texts: int = 0  # texts waiting to be laid against their other sources, in the background
    reports_open: int = 0  # open listener reports («Жалобы»)
    uploads_pending: int = 0  # sandboxed personal uploads awaiting review («Загрузки»)
    no_clean_audio: int = 0  # exhausted censored_audio cards awaiting monthly recheck («Чистой версии не нашлось»)


class TidyAreaOut(Schema):
    id: str
    title: str
    level: Literal["auto", "ask", "off"]


class TidyTrustOut(Schema):
    areas: list[TidyAreaOut]
    can_edit: bool


class TidyTrustIn(Schema):
    levels: dict[str, Literal["auto", "ask", "off"]]


class TidyRunOut(Schema):
    id: int
    started_at: datetime
    finished_at: datetime | None = None
    found: int
    done: int  # done by itself
    kinds: dict[str, int]  # of them, by kind, still accepted


class TidyRunRevertOut(Schema):
    reverted: int
    failed: int


class TwinClueOut(Schema):
    """A clue of a twin case: an alias in the name, recordings that sound the same, an album or catalog discography."""

    kind: Literal["alias", "sound", "album", "catalog"]
    text: str
    weight: float  # how much it says the two are one: the clues' sum against the bands decides


class TwinAlbumOut(Schema):
    """An album of a twin case as it is now."""

    id: int
    title: str
    artist: str
    tracks: int
    cover: str | None


class TwinTrackOut(Schema):
    """A track of a twin case: its name, artist and the file that plays."""

    id: int
    title: str
    artist: str
    file: str


class MovesOut(Schema):
    """What of a copy's goes to the track that stays: whether it is in the asker's «Любимое», in how many other
    playlists it stands, how many times it was listened to."""

    liked: bool
    playlists: int
    plays: int


class TwinAlbumMoveOut(Schema):
    source: TwinAlbumOut
    target: TwinAlbumOut


class TwinTrackMoveOut(Schema):
    gone: TwinTrackOut
    keep: TwinTrackOut
    moves: MovesOut


class TwinCaseOut(Schema):
    """What joining a twin case does to the library as it is now: each album of the one that goes into the album of
    that name of the one that stays, each recording of both into one track."""

    albums: list[TwinAlbumMoveOut]
    tracks: list[TwinTrackMoveOut]


class TidyEditionOut(Schema):
    """An edition of an album as a card of joining editions shows it."""

    id: int
    title: str
    artist: str
    source: Source
    sources: list[str] = []
    links: list[ServiceLinkOut] = []
    cover: str | None = None
    tracks: int
    date: str | None = None


class LyricsPairOut(Schema):
    """A censored line of a text and what it becomes."""

    was: str
    to: str
    source: str | None = None


class LyricsCoverageOut(Schema):
    fixed: int
    total: int


class LineSourceOut(Schema):
    source: str
    variant_id: int | None = None


class LineEvidenceOut(Schema):
    """Where a line of a text was read: the sources that have it."""

    line: int
    sources: list[LineSourceOut]


class CensorHitOut(Schema):
    """A censored word window detected on the isolated vocal stem."""

    at_ms: int
    end_ms: int
    word: str
    kind: str  # "mute" | "bleep"
    confidence: float = 0.0


class TidyShowOut(Schema):
    """What a page draws of a proposal's subject; which of the fields there are depends on the kind. Kept as
    `show_json` by the scan and completed as it is listed (`_out`); keys only the scan reads are not sent."""

    source_edition: TidyEditionOut | None = None
    target_edition: TidyEditionOut | None = None
    edition_warning: str | None = None
    attachment: bool | None = None
    # the choice made on a card that offered several ways to resolve a pair
    answer: Literal["project", "duplicate", "different_song"] | None = None
    # a transfer's match: the service it came from, the song as it named it, the transfer's row
    source: str | None = None
    title: str | None = None
    artist: str | None = None
    duration_s: int | None = None
    item_id: int | None = None
    separated_track_id: int | None = None
    what: str | None = None
    line: str | None = None
    cover: str | None = None
    album_id: int | None = None
    artist_id: int | None = None
    title_now: str | None = None
    # a version: the song's track it is a version of, and its library track
    of_title: str | None = None
    of_artist: str | None = None
    of_id: int | None = None
    label: str | None = None
    # a double: its file, the one that stays; its album and the other's; the library track that stays
    file: str | None = None
    album: str | None = None
    keep_title: str | None = None
    keep_file: str | None = None
    keep_album: str | None = None
    keep_id: int | None = None
    likeness: float | None = None  # «Послушайте»: how alike the two sound, in per cent
    clues: list[TwinClueOut] | None = None  # a twin: what tells the two are one person
    case: TwinCaseOut | None = None  # a twin, still open: its albums and tracks as they are now
    moves: MovesOut | None = None  # a double, still open
    ref: str | None = None  # a profile: the catalog's page to untie
    # an artist joined: who into, and the small photos of the one that joins and of the one it joins
    name: str | None = None
    into_name: str | None = None
    into_line: str | None = None
    into_id: int | None = None
    picture: str | None = None
    into_picture: str | None = None
    # a text: the lines to drop, its censored lines and what they become, where they were read, and their places in
    # the text as it is
    lines: list[str] | None = None
    pairs: list[LyricsPairOut] | None = None
    coverage: LyricsCoverageOut | None = None
    evidence: list[LineEvidenceOut] | None = None
    drop_at: list[int] | None = None
    fix_at: list[int] | None = None
    # censored_audio / truncated_audio: main file uid, detected vocal censorship windows, and trimmed line counts
    file_uid: str | None = None
    hits: list[CensorHitOut] | None = None
    kept_lines: int | None = None
    total_lines: int | None = None
    trimmed_start_lines: int | None = None
    trimmed_end_lines: int | None = None


class TidyProposalOut(Schema):
    id: int
    kind: TidyKind
    section: TidySection
    tab: Tab  # what it is about
    fix: str  # what is to be done of it
    subject_type: TidySubjectType
    subject_id: int
    was: str  # what the subject is, in words
    to: str  # what it would be
    show: TidyShowOut
    by: Literal["rule", "ai"]
    sure: bool
    why: str
    state: TidyState
    decided_at: datetime | None = None
    decided_by: str | None = None  # who answered; none and `auto` — it was done by itself
    auto: bool = False
    run_id: int | None = None  # the look-through that did it by itself


class WaitingOut(Schema):
    # spotify: the codes of recordings wanted from it; lyrics: how many texts wait to be read against other sources
    kind: Literal["artist", "track", "release", "spotify", "lyrics"]
    id: int
    title: str
    artist: str | None = None
    cover: str | None = None
    reason: str


class EvidenceEditionOut(Schema):
    id: int
    title: str
    artist: str
    cover: str | None = None
    tracks: int | None
    date: str | None = None
    sources: list[str] = []
    links: list[ServiceLinkOut] = []


class TitledCorrectionOut(CatalogCorrectionOut):
    title: str  # of the release or the track it corrects


class AlbumEvidenceOut(Schema):
    id: int
    title: str
    artist: str
    cover: str | None = None
    track_count: int | None
    editions: list[EvidenceEditionOut]
    corrections: list[TitledCorrectionOut]


class AcceptSureIn(Schema):
    tab: Tab
    fix: str | None = None


class AcceptSureOut(Schema):
    accepted: int
    failed: int


class AcceptIn(Schema):
    """The steps of a case left out (`twins.apply`): «artist», «album:<id>», «track:<id>»."""
    skip: list[str] = []
