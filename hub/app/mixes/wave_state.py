"""«Моя волна»: a session's state as it is kept between calls, and the limits a wave keeps to."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import select

from app.catalog.models import CatalogTrack
from app.db import session_scope
from app.matching.normalize import fingerprint
from app.mixes import candidates
from app.mixes.taste import Profile, artist_keys_of
from app.mixes.taste_build import build_profile
from app.mixes.taste_math import V2Profile
from app.mixes.taste_select import prepare
from app.models.accounts import User
from app.models.base import utcnow
from app.models.mixes import WaveSession
from app.models.plays import PlayEvent

log = logging.getLogger(__name__)


PLAY_KINDS = ("start", "skip", "finish")


BATCH = 5


HISTORY_MAX = 50


WAVE_MODES = {"normal": 0.22, "favorites": 0.65, "discover": 0.0, "popular": 0.25}  # target familiar share in Wave


ARTIST_GAP = 8  # an unfamiliar artist at most once in this many tracks


FAMILIAR_ARTIST_GAP = 12  # a familiar artist at most once in this many tracks


SEED_ARTIST_GAP = 4  # ... the artist a wave started from: at most once in this many


ALBUM_GAP = 4  # tracks from the same album stay spaced by at least this many positions when alternatives exist


LIKED_GAP = 5  # already-liked / favorites-only tracks at most once in this many (outside `favorites` mode)


SKIP_GAP_STEP = 10  # extra artist cooldown after 1 early skip / dislike


SKIP_MUTE_GAP = 40  # artist cooldown after 2+ early skips / dislikes in the same session


POPULAR_BOOST = 0.8  # extra popularity weight in `popular` mode


DISCOVER_LONG_TAIL = 0.15  # mild long-tail preference in `discover` mode


LIKED_DAMPING = 0.25  # slight damping on already-liked songs in `normal`/`popular` so unheard songs of familiar artists surface


POOL_LOW = 25  # fewer candidates left: the pool is refilled in the background


SIGNALS_MAX = 10  # the session's latest likes / skips its sound centers are made of


SKIP_ARTIST_PENALTY = 0.6  # per early skip of the artist in this session


SOUND_WEIGHT = 1.0  # × (closeness to the session's likes − to its skips)


CONTEXT_SOUND_WEIGHT = 2.0  # × multi-facet closeness to the finished list in continuous autoplay


QUEUED_BONUS = 0.3  # a track the client has queued already is not swapped for a hair better one


SESSION_RADIO = "session_radio"


ARTIST_SONGS = "artist_songs"


ARTIST_SONGS_MAX = 60  # the seed artist's library songs put in the pool


ARTIST_ALBUMS_MAX = 30  # ... read from this many of their albums


SESSION_WEIGHTS = {"seed": 10.0, SESSION_RADIO: 1.2, ARTIST_SONGS: 1.2}


TITLES = {"seed": "С чего началась волна", SESSION_RADIO: "Похоже на понравившееся",
          ARTIST_SONGS: "Песни исполнителя", "friends_taste": "Из вкусов друзей"}


IDLE = timedelta(hours=24)  # a session not asked for this long is over


KEEP = timedelta(days=7)  # ... and this long: its state is cleared to a summary (`CLEARED_KEYS`), the row stays


CLEARED_KEYS = ("version", "taste_model", "gens", "started", "started_familiar", "skips", "seeds_used", "downloads")


EMBED_NEW = 60  # new candidates without a vector whose previews go to the embedder per refill


VECTORS_TOP = 80  # best candidates whose vectors are asked for the session's sound centers


ASK_AGAIN_S = 60  # a vector the embedder did not have is asked again after this


REFILL_SEEDS = 3


class WaveError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def cand_json(c: candidates.Cand) -> dict[str, Any]:
    return {"track": c.track.model_dump(mode="json"), "gens": c.gens, "familiar": c.familiar,
            "nd_song_id": c.nd_song_id, "library_track_id": c.library_track_id, "sim": c.sim}


def cand_of(d: dict[str, Any]) -> candidates.Cand:
    return candidates.Cand(track=CatalogTrack.model_validate(d["track"]), gens=dict(d.get("gens") or {}),
                      familiar=bool(d.get("familiar")), nd_song_id=d.get("nd_song_id"),
                      library_track_id=d.get("library_track_id"), sim=d.get("sim"))


def fp_of(c: candidates.Cand) -> str:
    return fingerprint(c.track.artist, c.track.title)


def _recording_keys(c: candidates.Cand) -> set[str]:
    keys = {f"name:{fp_of(c)}"}
    if c.library_track_id is not None:
        keys.add(f"lib:{c.library_track_id}")
    if c.nd_song_id:
        keys.add(f"nd:{c.nd_song_id}")
    return keys


@dataclass
class Played:
    """A track of the session that started playing (the latest `HISTORY_MAX`)."""

    ref: str
    nd_song_id: str | None
    key: str  # the vector key
    artist: str  # artist key
    familiar: bool
    kind: str = "start"  # start/skip/finish (how it ended), like on top
    position_s: float | None = None
    track: dict[str, Any] | None = None  # the catalog track (the radio of a liked one, the download)


def played_artist_keys(p: Played) -> tuple[str, ...]:
    """Normalized keys of every artist credited on a played track (main + feat. guests)."""
    t = p.track or {}
    keys = artist_keys_of(t.get("artist"), t.get("artists"), t.get("title"))
    if p.artist and p.artist not in keys:
        return (p.artist, *keys)
    return keys or ((p.artist,) if p.artist else ())


@dataclass
class State:
    version: int = 2
    taste_model: str = "v1"  # Old JSON without a version always stays v1, regardless of current config.
    seen: set[str] = field(default_factory=set)
    signals: dict[str, dict[str, Any]] = field(default_factory=dict)
    positive_weights: dict[str, float] = field(default_factory=dict)
    space: dict[str, Any] | None = None
    pool: dict[str, candidates.Cand] = field(default_factory=dict)  # by ref: not handed out
    out: dict[str, candidates.Cand] = field(default_factory=dict)  # recent offers kept to attribute delayed play events
    offered: set[str] = field(default_factory=set)  # tracks already offered in this session
    played: list[Played] = field(default_factory=list)
    heard: set[str] = field(default_factory=set)  # fingerprints of every track started: never again
    skips: dict[str, int] = field(default_factory=dict)  # artist key -> early skips in the session
    pos: list[str] = field(default_factory=list)  # vector keys of the session's likes and finished tracks
    neg: list[str] = field(default_factory=list)  # ... of its early skips and dislikes
    radios: list[str] = field(default_factory=list)  # refs whose session radio was asked
    seeds_used: list[str] = field(default_factory=list)  # taste keys the refill took radios of
    started: int = 0
    started_familiar: int = 0
    downloads: list[str] = field(default_factory=list)  # refs downloaded for the session
    gens: dict[str, Any] = field(default_factory=dict)  # generator -> {tracks, seconds, error?, off?}
    seed_artist: str | None = None  # artist key of a wave by an artist: it plays more often (`SEED_ARTIST_GAP`)
    seed_year: int | None = None  # release year of a seed track (disables modern era penalty for old seeds)
    pos_tags: dict[str, float] = field(default_factory=dict)
    neg_tags: dict[str, float] = field(default_factory=dict)
    pos_pairs: dict[str, float] = field(default_factory=dict)
    neg_pairs: dict[str, float] = field(default_factory=dict)
    pos_moods_by_genre: dict[str, list[str]] = field(default_factory=dict)
    tag_filter: dict[str, str] = field(default_factory=dict)
    download_finished: bool = True  # False for continuous autoplay: stream only, never auto-download to disk
    event_prefix: str = "wave"  # "wave" or "continuous"
    context_keys: list[str] = field(default_factory=list)  # embedder keys of the finished list (autoplay)
    context_psim: dict[str, float] = field(default_factory=dict)  # candidate key -> closeness to finished list

    def dump(self) -> dict[str, Any]:
        return {"version": self.version, "taste_model": self.taste_model, "seen": sorted(self.seen),
                "signals": self.signals, "positive_weights": self.positive_weights, "space": self.space,
                "pool": [cand_json(c) for c in self.pool.values()], "out": [cand_json(c) for c in self.out.values()],
                "offered": sorted(self.offered), "played": [p.__dict__ for p in self.played],
                "heard": sorted(self.heard), "skips": self.skips,
                "pos": self.pos, "neg": self.neg, "radios": self.radios, "seeds_used": self.seeds_used,
                "started": self.started, "started_familiar": self.started_familiar, "downloads": self.downloads,
                "gens": self.gens, "seed_artist": self.seed_artist, "seed_year": self.seed_year,
                "pos_tags": self.pos_tags, "neg_tags": self.neg_tags,
                "pos_pairs": self.pos_pairs, "neg_pairs": self.neg_pairs,
                "pos_moods_by_genre": self.pos_moods_by_genre, "tag_filter": self.tag_filter,
                "download_finished": self.download_finished, "event_prefix": self.event_prefix,
                "context_keys": self.context_keys, "context_psim": self.context_psim}

    @classmethod
    def load(cls, d: dict[str, Any]) -> State:
        st = cls(version=int(d.get("version") or 1), taste_model="v2" if d.get("version") and
                 d.get("taste_model") == "v2" else "v1", seen=set(d.get("seen") or []),
                 signals=dict(d.get("signals") or {}), positive_weights=dict(d.get("positive_weights") or {}),
                 space=d.get("space"), skips=dict(d.get("skips") or {}),
                 pos=list(d.get("pos") or []), neg=list(d.get("neg") or []),
                 radios=list(d.get("radios") or []), seeds_used=list(d.get("seeds_used") or []),
                 started=int(d.get("started") or 0), started_familiar=int(d.get("started_familiar") or 0),
                 downloads=list(d.get("downloads") or []), gens=dict(d.get("gens") or {}),
                 heard=set(d.get("heard") or []), seed_artist=d.get("seed_artist"),
                 seed_year=int(d["seed_year"]) if d.get("seed_year") is not None else None,
                 pos_tags={str(k): float(v) for k, v in (d.get("pos_tags") or {}).items()},
                 neg_tags={str(k): float(v) for k, v in (d.get("neg_tags") or {}).items()},
                 pos_pairs={str(k): float(v) for k, v in (d.get("pos_pairs") or {}).items()},
                 neg_pairs={str(k): float(v) for k, v in (d.get("neg_pairs") or {}).items()},
                 pos_moods_by_genre={str(k): list(v) for k, v in (d.get("pos_moods_by_genre") or {}).items()},
                 tag_filter={str(k): str(v) for k, v in (d.get("tag_filter") or {}).items() if v in ("yes", "no")},
                 download_finished=bool(d.get("download_finished", True)),
                 event_prefix=str(d.get("event_prefix") or "wave"),
                 context_keys=list(d.get("context_keys") or []),
                 context_psim={str(k): float(v) for k, v in (d.get("context_psim") or {}).items()})
        st.pool = {c.track.ref: c for c in map(cand_of, d.get("pool") or [])}
        st.out = {c.track.ref: c for c in map(cand_of, d.get("out") or [])}
        st.offered = set(d["offered"]) if "offered" in d else {
            key for c in st.out.values() for key in _recording_keys(c)
        }
        st.played = [Played(**p) for p in d.get("played") or []]
        return st

    def known_fps(self) -> set[str]:
        return self.heard | {fp_of(c) for c in [*self.pool.values(), *self.out.values()]}


@dataclass
class Runtime:
    """What a session keeps in memory besides its row: the profile, the vectors asked, the lock, its tasks."""

    user_id: int
    mode: str
    state: State
    profile: Profile | None = None
    vectors: dict[str, list[float]] = field(default_factory=dict)
    asked: dict[str, float] = field(default_factory=dict)  # key -> when it was asked (monotonic)
    cand_tags: dict[str, tuple[str, ...]] = field(default_factory=dict)  # ref -> canonical (genre:..., mood:...)
    artist_match: dict[str, float] | None = None
    artist_match_loaded: bool = False
    collab_scores: dict[int, float] = field(default_factory=dict)
    collab_loaded: bool = False
    seed_vector_keys: list[str] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tasks: set[asyncio.Task] = field(default_factory=set)
    bg_tasks: set[asyncio.Task] = field(default_factory=set)  # non-blocking fire-and-forget work (preview embeds)
    refilling: bool = False
    # a session of another kind (the smart shuffle, app.mixes.smart) keeps its state in its own row, and a track
    # played to its end is not downloaded for it
    save: Callable[[str, Runtime], Awaitable[None]] | None = None
    download_finished: bool = True
    blocked: Callable[[candidates.Cand], bool] | None = None  # candidates the session never takes (its own songs...)
    last_active: float = field(default_factory=time.monotonic)


_rt: dict[str, Runtime] = {}
RT_TTL_S = IDLE.total_seconds()  # inactive in-memory sessions expire after 24 h (86400 s)


def prune_inactive(now: float | None = None) -> int:
    """Drop in-memory `Runtime` objects inactive for `RT_TTL_S` (24 h) so idle waves never linger."""
    cutoff = (time.monotonic() if now is None else now) - RT_TTL_S
    stale = [
        sid for sid, rt in _rt.items()
        if (last := getattr(rt, "last_active", None)) is not None and last < cutoff
    ]
    for sid in stale:
        if (rt := _rt.pop(sid, None)) is not None:
            for t in (*getattr(rt, "tasks", ()), *getattr(rt, "bg_tasks", ())):
                t.cancel()
    return len(stale)


async def _save(sid: str, rt: Runtime) -> None:
    async with session_scope() as s:
        row = await s.get(WaveSession, sid)
        if row is not None:
            row.state_json, row.updated_at = rt.state.dump(), utcnow()


async def _runtime(sid: str, user: User) -> Runtime:
    prune_inactive()
    rt = _rt.get(sid)
    if rt is None:
        async with session_scope() as s:
            row = await s.get(WaveSession, sid)
            if row is None or row.user_id != user.id or row.updated_at < utcnow() - IDLE:
                raise WaveError(404, "Волна закончилась: запустите новую")
            loaded = State.load(row.state_json or {})
            rt = Runtime(user_id=user.id, mode=row.mode, state=loaded, download_finished=loaded.download_finished)
            if "seen" not in (row.state_json or {}):
                # Legacy state has no event ledger. Preserve its already-saved learning
                # rather than applying the old journal again when an offline client retries.
                rt.state.seen.update((await s.execute(select(PlayEvent.event_id).where(
                    PlayEvent.user_id == user.id, PlayEvent.context == f"wave:{sid}",
                    PlayEvent.received_at <= row.updated_at))).scalars())
        rt = _rt.setdefault(sid, rt)
    elif rt.user_id != user.id:
        raise WaveError(404, "Волна закончилась: запустите новую")
    rt.last_active = time.monotonic()
    return rt


async def _profile(rt: Runtime, user: User) -> Profile:
    async with session_scope() as s:
        rt.profile = await build_profile(s, user, model=rt.state.taste_model)
    if isinstance(rt.profile, V2Profile):
        await prepare(rt.profile)
    return rt.profile
