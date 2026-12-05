"""The admin's insights (read-only): how listeners' taste and the Hub's picks fare."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.api.schemas.wave import WaveSeedOut
from app.schema import Schema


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
