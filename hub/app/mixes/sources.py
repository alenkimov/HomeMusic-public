"""Sources of «similar» tracks for mixes: YouTube Music radio, Last.fm, Yandex Music.

Deezer's radio, related artists and releases are `DeezerClient` methods (they answer with catalog tracks already);
everything here answers with names (`Hit`) that `app.mixes.resolve` matches with the catalog. Answers are kept in
`catalog_cache` for a week (`TTL_S`), except the personal «Моя волна» of Yandex.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import integrations, tag_taxonomy
from app.catalog import yandex
from app.catalog.cache import cache_get, cache_set, cached
from app.catalog.models import CatalogNotFound
from app.catalog.yandex import yandex_track_row
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS, ExternalError
from app.matching.score import score
from app.models.library import Track
from app.net import RETRY_STATUSES, RateLimiter, make_client, request_with_backoff
from app.providers.ytdlp import YTM_API_URL, YTM_SONGS_PARAMS
from app.providers.ytdlp_results import _parse_duration, ytm_client_version, ytm_item_to_candidate, ytm_items
from app.services import svc

log = logging.getLogger(__name__)

TTL_S = 7 * 86400
YTM_NEXT_URL = "https://music.youtube.com/youtubei/v1/next?prettyPrint=false"
LASTFM_URL = "https://ws.audioscrobbler.com/2.0/"
LASTFM_RATE = 5.0  # requests per second (Last.fm's terms)
LISTENBRAINZ_LABS_URL = "https://labs.api.listenbrainz.org/similar-artists/json"
LISTENBRAINZ_ACR_URL = "https://labs.api.listenbrainz.org/acr-lookup/json"
LISTENBRAINZ_META_ARTIST_URL = "https://api.listenbrainz.org/1/metadata/artist/"
LISTENBRAINZ_SIMILAR_ALGO = (
    "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
)
LISTENBRAINZ_LABS_RATE = 2.0


class SourceDown(ExternalError):
    """The source did not answer (not cached: asked again next time)."""


@dataclass
class Hit:
    """A track a source suggests, by name. `source_id`: its id there (YouTube video, Yandex track) — the key of
    what it turned out to be in the catalog (`source_map`)."""

    artist: str
    title: str
    duration_s: int | None = None
    source_id: str | None = None

    @classmethod
    def of(cls, d: dict[str, Any]) -> Hit:
        return cls(**{k: d.get(k) for k in ("artist", "title", "duration_s", "source_id")})


def _key(*parts: Any) -> str:
    raw = "|".join(" ".join(str(p).split()).casefold() for p in parts)
    return hashlib.sha1(raw.encode()).hexdigest() if len(raw) > 200 else raw


async def _cached_hits(key: str, produce) -> list[Hit]:
    async def run() -> list[dict[str, Any]]:
        return [asdict(h) for h in await produce()]

    return [Hit.of(x) for x in await cached(key, TTL_S, run) or []]


# --- YouTube Music radio ---------------------------------------------------------------------------------------


def _ytm_headers(version: str) -> dict[str, str]:
    return {"X-YouTube-Client-Name": "67", "X-YouTube-Client-Version": version, "Origin": "https://music.youtube.com"}


def _runs_text(o: dict | None) -> str:
    return "".join(r.get("text", "") for r in (o or {}).get("runs") or []).strip()


def radio_rows(data: Any) -> list[dict]:
    """The queue rows (`playlistPanelVideoRenderer`) of a `next` response, in order."""
    out: list[dict] = []
    stack = [data]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if isinstance(row := cur.get("playlistPanelVideoRenderer"), dict):
                out.append(row)
                continue
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))
    return out


def radio_hit(row: dict) -> Hit | None:
    """«title» + «artists • album • year» (a song) or «channel • views • likes» (a video)."""
    vid, title = row.get("videoId"), _runs_text(row.get("title"))
    runs = (row.get("longBylineText") or {}).get("runs") or []
    if not vid or not title or not runs:
        return None
    artists = [r["text"] for r in runs if (((r.get("navigationEndpoint") or {}).get("browseEndpoint") or {})
                                           .get("browseEndpointContextSupportedConfigs") or {})
               .get("browseEndpointContextMusicConfig", {}).get("pageType") == "MUSIC_PAGE_TYPE_ARTIST"]
    artist = ", ".join(artists) or "".join(r.get("text", "") for r in runs).split(" • ")[0].strip()
    length = _runs_text(row.get("lengthText"))
    return Hit(artist=artist, title=title, duration_s=_parse_duration(length) if length else None, source_id=vid)


async def _ytm_video_id(c: httpx.AsyncClient, artist: str, title: str) -> str | None:
    version = ytm_client_version()
    r = await c.post(YTM_API_URL, headers=_ytm_headers(version), json={
        "context": {"client": {"clientName": "WEB_REMIX", "clientVersion": version, "hl": "en"}},
        "query": f"{artist} - {title}", "params": YTM_SONGS_PARAMS})
    r.raise_for_status()

    best: tuple[float, str | None] = (0.0, None)
    for item in ytm_items(r.json().get("contents") or {})[:5]:
        if (cand := ytm_item_to_candidate(item)) is not None:
            sc = score(artist, title, cand.artist, cand.title).total
            if sc > best[0]:
                best = (sc, cand.provider_id)
    return best[1] if best[0] >= get_settings().cfg.matching.confirm_threshold else None


async def ytm_radio(artist: str, title: str) -> list[Hit]:
    """YouTube Music's radio of a track (`RDAMVM<videoId>`): ~50 tracks, the seed itself left out."""

    async def produce() -> list[Hit]:
        try:
            async with make_client(timeout=20) as c:
                vid = await _ytm_video_id(c, artist, title)
                if vid is None:
                    return []
                version = ytm_client_version()
                r = await c.post(YTM_NEXT_URL, headers=_ytm_headers(version), json={
                    "context": {"client": {"clientName": "WEB_REMIX", "clientVersion": version, "hl": "en"}},
                    "videoId": vid, "playlistId": f"RDAMVM{vid}", "isAudioOnly": True,
                    "enablePersistentPlaylistPanel": True})
                r.raise_for_status()
                rows = radio_rows(r.json())
        except (httpx.HTTPError, ValueError) as e:
            raise SourceDown(f"YouTube Music: {e!r}") from e
        return [h for row in rows if (h := radio_hit(row)) is not None and h.source_id != vid]

    return await _cached_hits(f"mix:ytm_radio:{_key(artist, title)}", produce)


# --- Last.fm -----------------------------------------------------------------------------------------------------

_lastfm_limiter: RateLimiter | None = None


async def lastfm_configured() -> bool:
    async with session_scope() as s:
        return await integrations.lastfm_connection(s) is not None


# Last.fm's refusal of a method for the key: not asked again for a day. Its 403 is always one — a key wrong or
# suspended, a method only Pro keys may call («Pro Required», 33, `track.getSimilar` since 2026-12) — never a
# passing failure to try again in a second
LASTFM_REFUSED_TTL_S = 86400
_LASTFM_RETRY = RETRY_STATUSES - {403}


def _lastfm_refused_key(method: str, key: str) -> str:
    return f"lfm:refused:{method}:{hashlib.sha256(key.encode()).hexdigest()[:12]}"


async def _lastfm(method: str, *, key: str | None = None, **params: Any) -> dict[str, Any]:
    """One call; an unknown artist/track (`error` 6) is an empty answer, other errors are `SourceDown`. A method
    Last.fm refused (403) is not asked again for a day."""
    global _lastfm_limiter
    if _lastfm_limiter is None:
        _lastfm_limiter = RateLimiter(LASTFM_RATE)
    key = key if key is not None else await integrations.lastfm_key()
    if not key:
        raise SourceDown("Last.fm не подключён")
    refused_key = _lastfm_refused_key(method, key)
    if refused := await cache_get(refused_key):
        raise SourceDown(f"Last.fm {method}: {refused}")
    q = {"method": method, "api_key": key, "format": "json", "autocorrect": 1, **params}
    try:
        async with make_client(timeout=20) as c:
            r = await request_with_backoff(c, "GET", LASTFM_URL, limiter=_lastfm_limiter, params=q, retries=2,
                                           retry_statuses=_LASTFM_RETRY)
        body = r.json()
    except (httpx.HTTPError, ValueError):
        raise SourceDown("Last.fm не ответил") from None
    if isinstance(body, dict) and body.get("error"):
        if body["error"] == 6:  # not found
            return {}
        why = f"{body.get('message')} ({body['error']})"
        if r.status_code == 403:
            await cache_set(refused_key, why, LASTFM_REFUSED_TTL_S)
        raise SourceDown(f"Last.fm {method}: {why}")
    return body if isinstance(body, dict) else {}


def _as_list(v: Any) -> list[dict]:
    return v if isinstance(v, list) else [v] if isinstance(v, dict) else []


async def lastfm_similar_tracks(artist: str, title: str, limit: int = 50) -> list[Hit]:
    async def produce() -> list[Hit]:
        body = await _lastfm("track.getSimilar", artist=artist, track=title, limit=limit)
        return [Hit(artist=(t.get("artist") or {}).get("name") or "", title=t.get("name") or "",
                    duration_s=int(t["duration"]) if str(t.get("duration") or "").isdigit() and int(t["duration"])
                    else None)
                for t in _as_list((body.get("similartracks") or {}).get("track")) if t.get("name")]

    return await _cached_hits(f"mix:lfm_track_sim:{_key(artist, title)}", produce)


async def lastfm_near_artists(artist: str, limit: int = 20) -> list[tuple[str, float]]:
    """The artists Last.fm holds to be like this one, nearest first, each with how near (`match`, 0…1: the share
    of listeners the two have in common, as Last.fm counts it)."""

    def match(a: dict) -> float:
        try:
            return max(0.0, min(1.0, float(a.get("match") or 0)))
        except (TypeError, ValueError):
            return 0.0

    async def produce() -> list[list]:
        body = await _lastfm("artist.getSimilar", artist=artist, limit=limit)
        return [[a["name"], match(a)] for a in _as_list((body.get("similarartists") or {}).get("artist")) if a.get("name")]

    return [(n, float(m)) for n, m in await cached(f"mix:lfm_artist_near:{limit}:{_key(artist)}", TTL_S, produce) or []]


async def lastfm_similar_artists(artist: str, limit: int = 20) -> list[str]:
    return [name for name, _ in await lastfm_near_artists(artist, limit)]


async def lastfm_artist_tags(artist: str, limit: int = 5) -> list[str]:
    """The artist's top tags (genres, moods): what a mix name is made of."""

    async def produce() -> list[str]:
        body = await _lastfm("artist.getTopTags", artist=artist)
        return [t["name"] for t in _as_list((body.get("toptags") or {}).get("tag"))[:limit] if t.get("name")]

    return await cached(f"mix:lfm_artist_tags:{_key(artist)}", TTL_S, produce) or []


LASTFM_TRACK_TAG_MIN_COUNT = 20
LASTFM_KNOWN_TAG_MIN_COUNT = 1


async def lastfm_track_tags(artist: str, title: str) -> list[str]:
    body = await _lastfm("track.getTopTags", artist=artist, track=title, autocorrect=0)
    out: list[str] = []
    for t in _as_list((body.get("toptags") or {}).get("tag")):
        name = t.get("name")
        if not name:
            continue
        count = int(t.get("count") or 0)
        if count >= LASTFM_TRACK_TAG_MIN_COUNT or (
            count >= LASTFM_KNOWN_TAG_MIN_COUNT and tag_taxonomy.is_known_tag(name)
        ):
            out.append(name)
    return out


# --- MusicBrainz / ListenBrainz Labs (free fallback when Last.fm is off or Pro-gated) ---------------------------

_lb_labs_limiter: RateLimiter | None = None


def _metabrainz_headers() -> dict[str, str]:
    """Identify honestly as an API client (MetaBrainz requires an app User-Agent and gates browser UAs)."""
    return {
        "User-Agent": get_settings().cfg.catalog.musicbrainz_user_agent,
        "Accept": "application/json",
    }


def _parse_lb_artist_tags(row: Mapping[str, object], limit: int) -> list[str]:
    tag_obj = row.get("tag")
    raw_tags = (tag_obj.get("artist") or ()) if isinstance(tag_obj, dict) else ()
    if not isinstance(raw_tags, (list, tuple)):
        return []
    ranked: list[tuple[int, int, str]] = []
    for entry in raw_tags:
        if not isinstance(entry, dict):
            continue
        label = " ".join(str(entry.get("tag") or "").split())
        if not label or label.startswith("_"):
            continue
        raw_cnt = entry.get("count")
        count = int(raw_cnt) if isinstance(raw_cnt, (int, float)) or (isinstance(raw_cnt, str) and raw_cnt.lstrip("-").isdigit()) else 0
        if count < 0:
            continue
        is_genre = 1 if entry.get("genre_mbid") else 0
        if not tag_taxonomy.is_trusted_mb_tag(label, is_genre=bool(is_genre), count=count):
            continue
        ranked.append((is_genre, count, label))
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2].casefold()))
    seen: set[str] = set()
    out: list[str] = []
    for _, _, label in ranked:
        low = label.casefold()
        if low not in seen:
            seen.add(low)
            out.append(label)
            if len(out) >= limit:
                break
    return out


async def listenbrainz_lookup_artist_mbids(pairs: list[tuple[str, str]]) -> list[str | None]:
    """Batch-resolve `(artist, title)` pairs to primary artist MBIDs via tokenless ListenBrainz `acr-lookup`."""
    global _lb_labs_limiter
    if not pairs:
        return []
    if _lb_labs_limiter is None:
        _lb_labs_limiter = RateLimiter(LISTENBRAINZ_LABS_RATE)
    out: list[str | None] = [None] * len(pairs)
    try:
        async with make_client(headers=_metabrainz_headers(), timeout=15) as c:
            for start in range(0, len(pairs), 25):
                chunk = pairs[start:start + 25]
                payload = [{"artist_credit_name": a.strip(), "recording_name": t.strip()} for a, t in chunk]
                r = await request_with_backoff(
                    c,
                    "POST",
                    LISTENBRAINZ_ACR_URL,
                    limiter=_lb_labs_limiter,
                    json=payload,
                    retries=1,
                    base_delay=1.0,
                )
                r.raise_for_status()
                body = r.json()
                if not isinstance(body, list):
                    continue
                for row in body:
                    if not isinstance(row, dict):
                        continue
                    idx = row.get("index")
                    mbids = row.get("artist_mbids") or ()
                    if isinstance(idx, int) and 0 <= idx < len(chunk) and isinstance(mbids, list) and mbids:
                        first = str(mbids[0] or "").strip()
                        if first:
                            out[start + idx] = first
    except (httpx.HTTPError, ValueError) as e:
        raise SourceDown(f"ListenBrainz acr-lookup: {e!r}") from e
    return out


async def listenbrainz_artist_tags_batch(pairs: dict[str, str], *, limit: int = 12) -> dict[str, list[str]]:
    """Fetch mirrored MusicBrainz genres/tags in two tokenless batch calls via ListenBrainz (`acr-lookup` +
    `/1/metadata/artist/`). Keys missing from the result were not matched by `acr-lookup`."""
    global _lb_labs_limiter
    clean_pairs = [(a, t) for a, t in pairs.items() if a.strip() and t.strip()]
    if not clean_pairs or limit <= 0:
        return {}
    mbids = await listenbrainz_lookup_artist_mbids(clean_pairs)
    artist_to_mbid = {a: m for (a, _), m in zip(clean_pairs, mbids, strict=True) if m}
    unique_mbids = sorted(set(artist_to_mbid.values()))
    if not unique_mbids:
        return {}
    if _lb_labs_limiter is None:
        _lb_labs_limiter = RateLimiter(LISTENBRAINZ_LABS_RATE)
    tags_by_mbid: dict[str, list[str]] = {}
    try:
        async with make_client(headers=_metabrainz_headers(), timeout=15) as c:
            for start in range(0, len(unique_mbids), 25):
                chunk = unique_mbids[start:start + 25]
                r = await request_with_backoff(
                    c,
                    "GET",
                    LISTENBRAINZ_META_ARTIST_URL,
                    limiter=_lb_labs_limiter,
                    params={"artist_mbids": ",".join(chunk), "inc": "tag"},
                    retries=1,
                    base_delay=1.0,
                )
                r.raise_for_status()
                body = r.json()
                if not isinstance(body, list):
                    continue
                for row in body:
                    if not isinstance(row, dict):
                        continue
                    mbid = str(row.get("artist_mbid") or row.get("mbid") or "").strip()
                    if mbid:
                        tags_by_mbid[mbid] = _parse_lb_artist_tags(row, limit)
    except (httpx.HTTPError, ValueError) as e:
        raise SourceDown(f"ListenBrainz metadata: {e!r}") from e
    return {a: list(tags_by_mbid.get(m) or ()) for a, m in artist_to_mbid.items()}


async def musicbrainz_artist_tags(artist: str, limit: int = 12) -> list[str]:
    """Free artist genres/tags from MusicBrainz (`inc=tags+genres`), cached for a week."""
    clean = artist.strip()
    if not clean or svc.musicbrainz is None or limit <= 0:
        return []

    async def produce() -> list[str]:
        mb = svc.musicbrainz
        if mb is None:
            return []
        try:
            mbid = await mb.find_artist_mbid(clean)
            if not mbid:
                return []
            return await mb.artist_tags(mbid, limit=limit)
        except CatalogNotFound:
            return []
        except (*EXTERNAL_ERRORS, ValueError) as e:
            raise SourceDown(f"MusicBrainz: {e!r}") from e

    return list(await cached(f"mix:mb_artist_tags:v2:{limit}:{_key(clean)}", TTL_S, produce) or [])


async def listenbrainz_near_artists(
    artist: str, limit: int = 30, *, title: str | None = None
) -> list[tuple[str, float]]:
    """Artists similar to `artist` from ListenBrainz Labs (`similar-artists`), scores normalized to 0…1.

    When `title` is provided, resolves the MBID via tokenless ListenBrainz `acr-lookup` first (avoiding
    `musicbrainz.org` completely), falling back to `svc.musicbrainz.find_artist_mbid()`.
    """
    global _lb_labs_limiter

    clean = artist.strip()
    clean_title = (title or "").strip()
    if not clean or limit <= 0 or (not clean_title and svc.musicbrainz is None):
        return []
    count = max(1, min(int(limit), 100))

    async def produce() -> list[list]:
        global _lb_labs_limiter
        mbid: str | None = None
        lookup_err: Exception | None = None
        if clean_title:
            try:
                found = await listenbrainz_lookup_artist_mbids([(clean, clean_title)])
                mbid = found[0] if found else None
            except SourceDown as e:
                lookup_err = e
        if not mbid and svc.musicbrainz is not None:
            try:
                mbid = await svc.musicbrainz.find_artist_mbid(clean)
            except CatalogNotFound:
                mbid = None
            except (*EXTERNAL_ERRORS, ValueError) as e:
                lookup_err = SourceDown(f"MusicBrainz: {e!r}")
        if not mbid:
            if lookup_err is not None:
                raise lookup_err
            return []
        if _lb_labs_limiter is None:
            _lb_labs_limiter = RateLimiter(LISTENBRAINZ_LABS_RATE)
        try:
            async with make_client(headers=_metabrainz_headers(), timeout=15) as c:
                r = await request_with_backoff(
                    c,
                    "GET",
                    LISTENBRAINZ_LABS_URL,
                    limiter=_lb_labs_limiter,
                    params={
                        "artist_mbids": mbid,
                        "algorithm": LISTENBRAINZ_SIMILAR_ALGO,
                    },
                    retries=1,
                    base_delay=1.0,
                )
                r.raise_for_status()
                body = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise SourceDown(f"ListenBrainz Labs: {e!r}") from e
        if not isinstance(body, list):
            return []
        best: dict[str, tuple[str, float]] = {}
        for row in body:
            if not isinstance(row, dict):
                continue
            item_mbid = str(row.get("artist_mbid") or "").strip()
            name = " ".join(str(row.get("name") or "").split())
            if not name or (item_mbid and item_mbid == mbid):
                continue
            score_val = row.get("score")
            if isinstance(score_val, (int, float)):
                raw_score = float(score_val)
            elif isinstance(score_val, str):
                try:
                    raw_score = float(score_val)
                except ValueError:
                    raw_score = 0.0
            else:
                raw_score = 0.0
            if raw_score <= 0:
                continue
            k = name.casefold()
            prev = best.get(k)
            if prev is None or raw_score > prev[1]:
                best[k] = (name, raw_score)
        if not best:
            return []
        ranked = sorted(best.values(), key=lambda x: -x[1])[:count]
        top_score = ranked[0][1]
        return [[name, max(0.0, min(1.0, raw_score / top_score))] for name, raw_score in ranked]

    cache_key = f"mix:lb_artist_near:{count}:{_key(clean)}"
    hit = await cache_get(cache_key)
    if hit is not None:
        return [(n, float(m)) for n, m in hit]
    rows = await produce()
    await cache_set(cache_key, rows, TTL_S if rows else 900)
    return [(n, float(m)) for n, m in rows]


async def artist_map_near(s: AsyncSession, name: str, limit: int) -> list[tuple[str, float]]:
    """Nearest artists for «Карта»: prefers Last.fm when configured, falling back to tokenless ListenBrainz Labs."""
    clean = name.strip()
    if not clean:
        return []
    if await lastfm_configured():
        try:
            near = await lastfm_near_artists(clean, limit)
            if near:
                return near
        except SourceDown as e:
            log.info("artist_map: last.fm unavailable for %s (%s); falling back to ListenBrainz", clean, e)
    sample_title = await s.scalar(
        select(Track.title)
        .where(Track.artist.ilike(clean), Track.title != "")
        .order_by(Track.id.desc())
        .limit(1)
    )
    return await listenbrainz_near_artists(clean, limit, title=sample_title)


# --- Yandex Music ------------------------------------------------------------------------------------------------


def _yandex_rows(tracks: Any) -> list[Hit]:
    out: list[Hit] = []
    for t in tracks or []:
        if (row := yandex_track_row(t)) is not None:
            artists = row.get("artists") or [row["artist"]]
            out.append(Hit(artist=artists[0] if artists else row["artist"], title=row["title"],
                           duration_s=row.get("duration_s"), source_id=str(getattr(t, "id", "") or "") or None))
    return out


async def _yandex_find(artist: str, title: str, duration_s: int | None) -> str | None:
    res = await yandex.yandex_client().search(f"{artist} {title}", type_="track")
    tracks = res.tracks.results[:5] if res is not None and res.tracks is not None else []
    best: tuple[float, str | None] = (0.0, None)
    for t, h in zip(tracks, _yandex_rows(tracks), strict=False):
        sc = score(artist, title, h.artist, h.title, query_duration=duration_s, cand_duration=h.duration_s).total
        if sc > best[0]:
            best = (sc, str(t.id))
    return best[1] if best[0] >= get_settings().cfg.matching.auto_threshold else None


async def _yandex_similar(artist: str, title: str, duration_s: int | None) -> list[Hit]:
    track_id = await _yandex_find(artist, title, duration_s)
    if track_id is None:
        return []
    sim = await yandex.yandex_client().tracks_similar(track_id)
    return _yandex_rows(sim.similar_tracks if sim is not None else [])


async def yandex_similar(artist: str, title: str, duration_s: int | None = None) -> list[Hit]:
    """Yandex's «similar» to a track (no token): goes into little-known artists — the «Незнакомое» generator."""

    async def produce() -> list[Hit]:
        try:
            return await _yandex_similar(artist, title, duration_s)
        except (*EXTERNAL_ERRORS, ValueError, KeyError) as e:
            raise SourceDown(f"Yandex: {e!r}") from e

    return await _cached_hits(f"mix:ym_similar:{_key(artist, title)}", produce)


async def _yandex_wave(token: str, rounds: int) -> list[Hit]:
    client = yandex.yandex_client(token)
    out: list[Hit] = []
    seen: set[str] = set()
    last: str | None = None
    for _ in range(rounds):
        res = await client.rotor_station_tracks("user:onyourwave", queue=last)
        tracks = [x.track for x in (res.sequence if res is not None else []) if getattr(x, "track", None)]
        fresh = [h for h in _yandex_rows(tracks) if h.source_id not in seen]
        if not fresh:
            break
        out += fresh
        seen.update(h.source_id for h in fresh if h.source_id)
        last = fresh[-1].source_id
    return out


async def yandex_wave(token: str, rounds: int = 6) -> list[Hit]:
    """«Моя волна» of the Yandex account an import signed in with (M7): personal, never cached. Yandex may refuse it
    (no Plus, a region): `SourceDown`, the generator stays off."""
    try:
        return await _yandex_wave(token, rounds)
    except (*EXTERNAL_ERRORS, ValueError, KeyError) as e:
        raise SourceDown(f"Yandex wave: {e!r}") from e


def interleave(lists: list[list[Any]]) -> list[Any]:
    out: list[Any] = []
    for i in range(max((len(x) for x in lists), default=0)):
        out += [x[i] for x in lists if i < len(x)]
    return out
