"""MusicBrainz catalog client (MBIDs): artist matching via url-rels, full discographies (albums, EPs, singles),
best Official release tracklists with ISRCs, Cover Art Archive artwork, and album/recording search.

Respects MusicBrainz's 1 req/s rate limit with automatic 503 backoff and multi-day caching.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections.abc import Iterable, Mapping
from datetime import date

import httpx

from app import tag_taxonomy
from app.catalog.cache import cached
from app.catalog.models import (
    ArtistPage,
    CatalogAlbum,
    CatalogArtist,
    CatalogNotFound,
    CatalogTrack,
    RecordType,
    SearchResults,
    make_ref,
)
from app.config import CatalogCfg
from app.errors import ExternalError
from app.library.artists import fold as fold_artist
from app.library.artists import key as artist_key
from app.net import RETRY_STATUSES, RateLimiter, make_client, request_with_backoff

log = logging.getLogger(__name__)

BASE_URL = "https://musicbrainz.org/ws/2"
CAA_URL = "https://coverartarchive.org"
TTL_S = 86400
ARTIST_TTL_S = 7 * 86400
ALBUM_TTL_S = 14 * 86400
MATCH_TTL_S = 14 * 86400
DOWN_COOLDOWN_S = 60.0
_MB_RETRY = RETRY_STATUSES - {503}

JsonDict = Mapping[str, object]
QueryParam = str | int | float | bool | None


def _as_dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _as_dicts(value: object) -> list[dict[str, object]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_strs(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _as_score(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return 0

_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
_SKIP_SECONDARY_TYPES = frozenset({"Interview", "Spokenword", "Audiobook", "Audio drama", "DJ-mix"})
_SP_ARTIST_RE = re.compile(r"open\.spotify\.com/artist/([A-Za-z0-9]+)")
_AM_ARTIST_RE = re.compile(r"music\.apple\.com/(?:[a-z]{2}/)?artist/(?:[^/]+/)?(\d+)")
_DZ_ARTIST_RE = re.compile(r"deezer\.com/(?:[a-z]{2}/)?artist/(\d+)")
_YM_ARTIST_RE = re.compile(r"music\.yandex\.[a-z]+/artist/(\d+)")


class MusicBrainzError(ExternalError):
    """MusicBrainz returned an unexpected response."""


def _esc(s: str) -> str:
    return _LUCENE_SPECIAL.sub(r"\\\1", s.strip())


def _parse_date(value: object) -> date | None:
    if not isinstance(value, str) or len(value) < 10:  # "1988" / "1988-01" are too coarse for a date
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _parse_year(value: object) -> int | None:
    if not isinstance(value, str) or len(value) < 4:
        return None
    head = value[:4]
    if head.isdigit():
        y = int(head)
        if 1900 <= y <= 2100:
            return y
    return None


def _key(prefix: str, *parts: object) -> str:
    raw = "|".join(" ".join(str(p).split()).casefold() for p in parts)
    if len(raw) > 200:
        raw = hashlib.sha1(raw.encode()).hexdigest()
    return f"{prefix}:{raw}"


def _credit_names(credits: list[dict[str, object]]) -> list[str]:
    return [_as_str(c.get("name")) or _as_str(_as_dict(c.get("artist")).get("name")) for c in credits if c]


def _credit_refs(credits: list[dict[str, object]]) -> list[str | None]:
    out: list[str | None] = []
    for c in credits:
        if not c:
            continue
        aid = _as_str(_as_dict(c.get("artist")).get("id"))
        out.append(make_ref("mb", aid) if aid else None)
    return out


def caa_covers(rg_id: str) -> tuple[str, str]:
    """Cover Art Archive URLs (proxied & cached locally by `app.covers`)."""
    return (
        f"{CAA_URL}/release-group/{rg_id}/front-500",
        f"{CAA_URL}/release-group/{rg_id}/front-250",
    )


def extract_streaming_refs(relations: list[dict[str, object]]) -> set[str]:
    """Extract canonical catalog artist refs (`sp:`, `am:`, `dz:`, `ym:`) from MusicBrainz `url-rels`."""
    found: set[str] = set()
    for rel in relations or []:
        url = _as_str(_as_dict(rel.get("url")).get("resource"))
        if not url:
            continue
        if m := _SP_ARTIST_RE.search(url):
            found.add(f"sp:{m.group(1)}")
        elif m := _AM_ARTIST_RE.search(url):
            found.add(f"am:{m.group(1)}")
        elif m := _DZ_ARTIST_RE.search(url):
            found.add(f"dz:{m.group(1)}")
        elif m := _YM_ARTIST_RE.search(url):
            found.add(f"ym:{m.group(1)}")
    return found


def map_record_type(primary: str | None, secondary: list[str] | None = None) -> RecordType | None:
    """Map MusicBrainz release-group primary/secondary types to HomeMusic `RecordType` (or None to skip)."""
    sec = set(secondary or [])
    if sec & _SKIP_SECONDARY_TYPES:
        return None
    if "Compilation" in sec:
        return "compile"
    p = (primary or "").strip().lower()
    if p == "album":
        return "album"
    if p == "ep":
        return "ep"
    if p == "single":
        return "single"
    return None


def map_recording(r: JsonDict) -> CatalogTrack:
    credits = _as_dicts(r.get("artist-credit"))
    names = [n for n in _credit_names(credits) if n]
    refs = _credit_refs(credits)
    first_artist = _as_dict(credits[0].get("artist")) if credits else {}
    first_artist_id = _as_str(first_artist.get("id"))
    releases = _as_dicts(r.get("releases"))
    rel = releases[0] if releases else {}
    rel_names = [n for n in _credit_names(_as_dicts(rel.get("artist-credit"))) if n]
    rg_id = _as_str(_as_dict(rel.get("release-group")).get("id")) or _as_str(rel.get("id"))
    track_no = disc_no = None
    media = _as_dicts(rel.get("media"))
    if media:
        pos = media[0].get("position")
        disc_no = pos if isinstance(pos, int) and not isinstance(pos, bool) else None
        media_tracks = _as_dicts(media[0].get("track"))
        tr = media_tracks[0] if media_tracks else {}
        num = str(tr.get("number") or "")
        track_no = int(num) if num.isdigit() else None
    length = r.get("length")
    isrcs = _as_strs(r.get("isrcs"))
    cover_url, cover_small_url = caa_covers(rg_id) if rg_id else (None, None)
    rec_id = _as_str(r.get("id"))
    return CatalogTrack(
        ref=make_ref("mb", rec_id),
        source="mb",
        id=rec_id,
        title=_as_str(r.get("title")),
        artist=names[0] if names else "",
        artists=names,
        artist_refs=refs,
        artist_ref=make_ref("mb", first_artist_id) if first_artist_id else None,
        album_ref=make_ref("mb", rg_id) if rg_id else None,
        album_title=_as_str(rel.get("title")) or None,
        album_artist=rel_names[0] if rel_names else None,
        duration_s=round(length / 1000) if isinstance(length, int | float) and not isinstance(length, bool) and length > 0 else None,
        track_no=track_no,
        disc_no=disc_no,
        isrc=isrcs[0] if isrcs else None,
        release_date=_parse_date(r.get("first-release-date")) or _parse_date(rel.get("date")),
        cover_url=cover_url,
        cover_small_url=cover_small_url,
    )


def map_mb_artist(a: JsonDict) -> CatalogArtist:
    aid = _as_str(a.get("id"))
    return CatalogArtist(ref=make_ref("mb", aid), source="mb", id=aid, name=_as_str(a.get("name")))


def map_release_group(rg: JsonDict, *, fallback_artist: CatalogArtist | None = None) -> CatalogAlbum | None:
    rtype = map_record_type(_as_str(rg.get("primary-type")) or None, _as_strs(rg.get("secondary-types")))
    if rtype is None:
        return None
    rg_id = _as_str(rg.get("id"))
    title = _as_str(rg.get("title")).strip()
    if not rg_id or not title:
        return None
    credits = _as_dicts(rg.get("artist-credit"))
    names = [n for n in _credit_names(credits) if n]
    refs = _credit_refs(credits)
    artist = names[0] if names else (fallback_artist.name if fallback_artist else "")
    artist_ref = refs[0] if refs and refs[0] else (fallback_artist.ref if fallback_artist else None)
    raw_date = rg.get("first-release-date")
    rel_date = _parse_date(raw_date)
    year = rel_date.year if rel_date else _parse_year(raw_date)
    cover_url, cover_small_url = caa_covers(rg_id)
    return CatalogAlbum(
        ref=make_ref("mb", rg_id),
        source="mb",
        id=rg_id,
        title=title,
        artist=artist,
        artist_ref=artist_ref,
        artists=names or ([artist] if artist else []),
        artist_refs=refs or ([artist_ref] if artist_ref else []),
        record_type=rtype,
        release_date=rel_date,
        year=year,
        cover_url=cover_url,
        cover_small_url=cover_small_url,
        tracks=None,
    )


def pick_best_release(releases: list[dict[str, object]]) -> dict[str, object] | None:
    """Select the cleanest Official release from a release-group (preferring Digital Media, durations, ISRCs)."""
    if not releases:
        return None

    def score(rel: JsonDict) -> tuple[float, int]:
        pts = 0.0
        status = _as_str(rel.get("status")).strip()
        if status == "Official":
            pts += 100.0
        elif status in ("Bootleg", "Pseudo-Release"):
            pts -= 200.0

        media = _as_dicts(rel.get("media"))
        formats = {_as_str(m.get("format")).strip().lower() for m in media}
        if "digital media" in formats:
            pts += 30.0
        elif "cd" in formats:
            pts += 15.0

        country = _as_str(rel.get("country")).upper()
        if country == "XW":
            pts += 20.0
        elif country in ("RU", "US", "GB", "XE"):
            pts += 10.0

        tracks = [t for m in media for t in _as_dicts(m.get("tracks"))]
        if tracks:
            def _len_ms(tr: JsonDict) -> float:
                raw_len = tr.get("length")
                if raw_len is None:
                    raw_len = _as_dict(tr.get("recording")).get("length")
                return float(raw_len) if isinstance(raw_len, int | float) and not isinstance(raw_len, bool) else 0.0

            timed = sum(1 for t in tracks if _len_ms(t) > 0)
            if timed / len(tracks) >= 0.8:
                pts += 40.0
            elif timed > 0:
                pts += 15.0
            has_isrc = any(_as_strs(_as_dict(t.get("recording")).get("isrcs")) for t in tracks)
            if has_isrc:
                pts += 20.0
        else:
            pts -= 100.0

        if _parse_date(rel.get("date")) is not None:
            pts += 10.0
        if rel.get("barcode"):
            pts += 5.0

        return pts, len(tracks)

    return max(releases, key=score)


def map_release_album(rel: JsonDict, *, rg_id_override: str | None = None) -> CatalogAlbum:
    rg = _as_dict(rel.get("release-group"))
    rg_id = rg_id_override or _as_str(rg.get("id")) or _as_str(rel.get("id"))
    rtype = map_record_type(_as_str(rg.get("primary-type")) or None, _as_strs(rg.get("secondary-types"))) or "album"
    credits = _as_dicts(rel.get("artist-credit")) or _as_dicts(rg.get("artist-credit"))
    names = [n for n in _credit_names(credits) if n]
    refs = _credit_refs(credits)
    album_artist = names[0] if names else ""
    album_artist_ref = refs[0] if refs else None
    raw_date = rg.get("first-release-date") or rel.get("date")
    rel_date = _parse_date(raw_date) or _parse_date(rel.get("date"))
    year = rel_date.year if rel_date else (_parse_year(raw_date) or _parse_year(rel.get("date")))
    cover_url, cover_small_url = caa_covers(rg_id)

    tracks: list[CatalogTrack] = []
    for disc_idx, medium in enumerate(_as_dicts(rel.get("media")), start=1):
        med_pos = medium.get("position")
        disc_no = med_pos if isinstance(med_pos, int) and not isinstance(med_pos, bool) else disc_idx
        for pos_idx, tr in enumerate(_as_dicts(medium.get("tracks")), start=1):
            rec = _as_dict(tr.get("recording"))
            rec_id = _as_str(rec.get("id")) or _as_str(tr.get("id"))
            if not rec_id:
                continue
            t_credits = _as_dicts(tr.get("artist-credit")) or _as_dicts(rec.get("artist-credit")) or credits
            t_names = [n for n in _credit_names(t_credits) if n] or ([album_artist] if album_artist else [])
            t_refs = _credit_refs(t_credits) or ([album_artist_ref] if album_artist_ref else [])
            length = tr.get("length") or rec.get("length")
            num_raw = str(tr.get("number") or "")
            tr_pos = tr.get("position")
            fallback_pos = tr_pos if isinstance(tr_pos, int) and not isinstance(tr_pos, bool) else pos_idx
            track_no = int(num_raw) if num_raw.isdigit() else fallback_pos
            isrcs = _as_strs(rec.get("isrcs"))
            tracks.append(
                CatalogTrack(
                    ref=make_ref("mb", rec_id),
                    source="mb",
                    id=rec_id,
                    title=(_as_str(tr.get("title")) or _as_str(rec.get("title"))).strip(),
                    artist=t_names[0] if t_names else album_artist,
                    artists=t_names,
                    artist_refs=t_refs,
                    credits_complete=bool(t_names),
                    artist_ref=t_refs[0] if t_refs else album_artist_ref,
                    album_ref=make_ref("mb", rg_id),
                    album_title=(_as_str(rel.get("title")) or _as_str(rg.get("title"))).strip(),
                    album_artist=album_artist,
                    duration_s=round(length / 1000) if isinstance(length, int | float) and not isinstance(length, bool) and length > 0 else None,
                    track_no=track_no,
                    disc_no=disc_no,
                    isrc=isrcs[0] if isrcs else None,
                    release_date=rel_date,
                    cover_url=cover_url,
                    cover_small_url=cover_small_url,
                )
            )

    return CatalogAlbum(
        ref=make_ref("mb", rg_id),
        source="mb",
        id=rg_id,
        title=(_as_str(rg.get("title")) or _as_str(rel.get("title"))).strip(),
        artist=album_artist,
        artist_ref=album_artist_ref,
        artists=names,
        artist_refs=refs,
        record_type=rtype,
        release_date=rel_date,
        year=year,
        cover_url=cover_url,
        cover_small_url=cover_small_url,
        nb_tracks=len(tracks) or None,
        upc=_as_str(rel.get("barcode")).strip() or None,
        tracks=tracks,
    )


class MusicBrainzClient:
    """Async MusicBrainz catalog client; rate-limited to 0.9 req/s with 503 backoff and long-lived caching."""

    def __init__(self, cfg: CatalogCfg, client: httpx.AsyncClient | None = None):
        self.cfg = cfg
        self._own_client = client is None
        self._client = client or make_client(
            headers={"User-Agent": cfg.musicbrainz_user_agent, "Accept": "application/json"},
            http2=False,
        )
        if client is not None:
            self._client.headers["User-Agent"] = cfg.musicbrainz_user_agent
        self._limiter = RateLimiter(0.9)
        self._down_until = 0.0

    async def aclose(self) -> None:
        if self._own_client:
            await self._client.aclose()

    async def _get(self, path: str, params: Mapping[str, QueryParam]) -> dict[str, object]:
        if self._down_until > time.monotonic():
            raise MusicBrainzError(f"MB {path} -> cooldown")
        last_status = 0
        for attempt in range(3):
            try:
                resp = await request_with_backoff(
                    self._client,
                    "GET",
                    f"{BASE_URL}/{path.lstrip('/')}",
                    limiter=self._limiter,
                    params={**params, "fmt": "json"},
                    retries=0,
                    base_delay=1.0,
                    retry_statuses=_MB_RETRY,
                )
            except (httpx.TransportError, httpx.TimeoutException) as e:
                if attempt < 2:
                    await asyncio.sleep(2.0 * (attempt + 1))
                    continue
                self._down_until = time.monotonic() + DOWN_COOLDOWN_S
                log.warning("musicbrainz: %s failed (%s) — pausing MB calls for %.0fs", path, type(e).__name__, DOWN_COOLDOWN_S)
                raise MusicBrainzError(f"MB {path} -> {type(e).__name__}") from e
            last_status = resp.status_code
            if resp.status_code == 200:
                self._down_until = 0.0
                try:
                    payload = resp.json()
                    return payload if isinstance(payload, dict) else {}
                except ValueError as e:
                    raise MusicBrainzError(f"MB {path}: invalid JSON") from e
            if resp.status_code == 404:
                self._down_until = 0.0
                raise CatalogNotFound(f"mb:{path}")
            if resp.status_code == 503 and attempt < 2:
                await asyncio.sleep(1.8 * (attempt + 1))
                continue
            raise MusicBrainzError(f"MB {path} -> HTTP {resp.status_code}")
        raise MusicBrainzError(f"MB {path} -> HTTP {last_status}")

    async def _search(self, entity: str, query: str, limit: int) -> dict[str, object]:
        return await self._get(entity, {"query": query, "limit": limit})

    async def search_recordings(self, artist: str, title: str, limit: int = 5) -> list[CatalogTrack]:
        """Recordings matching title + artist (best score first)."""

        async def produce() -> list[dict[str, object]]:
            query = f'recording:"{_esc(title)}" AND artist:"{_esc(artist)}"'
            data = await self._search("recording", query, limit)
            return [map_recording(r).model_dump(mode="json") for r in _as_dicts(data.get("recordings"))]

        rows = await cached(_key("mb:recordings", limit, artist, title), TTL_S, produce)
        return [CatalogTrack.model_validate(x) for x in rows]

    async def search_artists(self, q: str, limit: int = 5) -> list[CatalogArtist]:
        async def produce() -> list[dict[str, object]]:
            data = await self._search("artist", f'artist:"{_esc(q)}"', limit)
            return [map_mb_artist(a).model_dump(mode="json") for a in _as_dicts(data.get("artists"))]

        rows = await cached(_key("mb:artists", limit, q), TTL_S, produce)
        return [CatalogArtist.model_validate(x) for x in rows]

    async def search_albums(self, q: str, limit: int = 10) -> list[CatalogAlbum]:
        """Search release-groups (albums, EPs, singles) by free-text query."""

        async def produce() -> list[dict[str, object]]:
            data = await self._search("release-group", _esc(q), limit * 2)
            out: list[dict[str, object]] = []
            for rg in _as_dicts(data.get("release-groups")):
                mapped = map_release_group(rg)
                if mapped is not None:
                    out.append(mapped.model_dump(mode="json"))
                    if len(out) >= limit:
                        break
            return out

        rows = await cached(_key("mb:search-albums", limit, q), TTL_S, produce)
        return [CatalogAlbum.model_validate(x) for x in rows]

    async def search(
        self,
        q: str,
        *,
        kinds: tuple[str, ...] = ("album", "artist"),
        limit: int = 8,
    ) -> SearchResults:
        albums = await self.search_albums(q, limit=limit) if "album" in kinds else []
        artists = await self.search_artists(q, limit=min(limit, 5)) if "artist" in kinds else []
        return SearchResults(artists=artists, albums=albums)

    async def find_artist(
        self,
        name: str,
        *,
        known_refs: Iterable[str] = (),
        known_titles: Iterable[str] = (),
    ) -> CatalogArtist | None:
        """Resolve an artist's MusicBrainz profile accurately using `url-rels` (streaming ID match)
        or >= 2 overlapping release titles to prevent namesake collisions."""
        want_refs = {r for r in known_refs if r.startswith(("sp:", "am:", "dz:", "ym:"))}
        want_titles = {fold_artist(t) for t in known_titles if t} - {""}
        want_key = artist_key(name)
        cache_key = _key("mb:find-artist", want_key, *sorted(want_refs)[:4])

        async def produce() -> dict[str, object]:
            candidates = await self.search_artists(name, limit=5)
            same_name = [a for a in candidates if artist_key(a.name) == want_key][:3]
            if not same_name:
                return {}
            for cand in same_name:
                try:
                    detail = await self._get(f"artist/{cand.id}", {"inc": "url-rels"})
                except (CatalogNotFound, MusicBrainzError) as e:
                    log.debug("musicbrainz: url-rels lookup skipped for %s: %r", cand.id, e)
                    continue
                if want_refs and (extract_streaming_refs(_as_dicts(detail.get("relations"))) & want_refs):
                    return cand.model_dump(mode="json")
            if want_titles:
                for cand in same_name[:2]:
                    try:
                        page = await self.get_artist_page(cand.id)
                    except (CatalogNotFound, MusicBrainzError) as e:
                        log.debug("musicbrainz: artist page lookup skipped for %s: %r", cand.id, e)
                        continue
                    mb_titles = {fold_artist(a.title) for a in page.albums} - {""}
                    if len(mb_titles & want_titles) >= 2:
                        return cand.model_dump(mode="json")
            return {}

        raw = await cached(cache_key, MATCH_TTL_S, produce)
        return CatalogArtist.model_validate(raw) if raw else None

    async def find_artist_mbid(self, name: str) -> str | None:
        """Resolve an artist's MBID by exact normalized name, preferring the highest MusicBrainz search score."""
        want_key = artist_key(name)
        if not want_key:
            return None

        async def produce() -> str:
            data = await self._search("artist", f'artist:"{_esc(name)}"', 5)
            exact = [
                a for a in _as_dicts(data.get("artists"))
                if a.get("id") and artist_key(_as_str(a.get("name"))) == want_key
            ]
            if not exact:
                return ""
            best = max(exact, key=lambda a: _as_score(a.get("score")))
            return _as_str(best.get("id"))

        found = await cached(_key("mb:artist-mbid", want_key), MATCH_TTL_S, produce)
        return str(found) if found else None

    async def artist_tags(self, mbid: str, *, limit: int = 12) -> list[str]:
        """Curated MusicBrainz `genres` and folksonomy `tags` for an artist MBID (genres first, by vote count)."""
        ident = mbid.strip()
        if not ident or limit <= 0:
            return []

        async def produce() -> list[str]:
            data = await self._get(f"artist/{ident}", {"inc": "tags+genres"})
            ranked: list[tuple[int, int, str]] = []
            for is_genre, field in ((1, "genres"), (0, "tags")):
                for raw in _as_dicts(data.get(field)):
                    label = " ".join(_as_str(raw.get("name")).split())
                    if not label:
                        continue
                    count_val = raw.get("count")
                    if isinstance(count_val, bool):
                        count = 0
                    elif isinstance(count_val, int):
                        count = count_val
                    elif isinstance(count_val, str):
                        try:
                            count = int(count_val)
                        except ValueError:
                            count = 0
                    else:
                        count = 0
                    if count < 0:
                        continue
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
                    if len(out) >= 30:
                        break
            return out

        rows: list[str] | None = await cached(f"mb:artist-tags:v2:{ident}", ARTIST_TTL_S, produce)
        return rows[:limit] if rows else []

    async def get_artist_page(self, mbid: str) -> ArtistPage:
        """Fetch an artist's MusicBrainz discography (albums, EPs, and singles; tracklists loaded lazily)."""

        async def produce() -> dict[str, object]:
            art_raw = await self._get(f"artist/{mbid}", {})
            artist = map_mb_artist(art_raw)
            rgs: list[dict[str, object]] = []
            offset = 0
            limit = 100
            for _ in range(3):  # up to 300 release-groups
                page_raw = await self._get("release-group", {"artist": mbid, "limit": limit, "offset": offset})
                batch = _as_dicts(page_raw.get("release-groups"))
                rgs.extend(batch)
                total = _as_score(page_raw.get("release-group-count")) or len(rgs)
                if len(rgs) >= total or not batch:
                    break
                offset += limit

            albums: list[CatalogAlbum] = []
            seen: set[str] = set()
            for rg in rgs:
                mapped = map_release_group(rg, fallback_artist=artist)
                if mapped is not None and mapped.ref not in seen:
                    seen.add(mapped.ref)
                    albums.append(mapped)
            albums.sort(
                key=lambda a: (
                    a.release_date.year if a.release_date else (a.year or 0),
                    a.release_date.month if a.release_date else 0,
                    a.release_date.day if a.release_date else 0,
                ),
                reverse=True,
            )
            return ArtistPage(artist=artist, top_tracks=[], albums=albums).model_dump(mode="json")

        raw = await cached(f"mb:artist-page:{mbid}", ARTIST_TTL_S, produce)
        return ArtistPage.model_validate(raw)

    async def get_album(self, rg_or_rel_id: str) -> CatalogAlbum:
        """Fetch a release-group's (or direct release's) best Official tracklist, ISRCs, and CAA cover."""

        async def produce() -> dict[str, object]:
            data = await self._get(
                "release",
                {
                    "release-group": rg_or_rel_id,
                    "inc": "recordings+isrcs+artist-credits+media+release-groups",
                    "limit": 25,
                },
            )
            releases = _as_dicts(data.get("releases"))
            best = pick_best_release(releases)
            if best is not None:
                return map_release_album(best, rg_id_override=rg_or_rel_id).model_dump(mode="json")
            # Fallback: caller may have passed a direct release MBID rather than a release-group MBID
            direct = await self._get(
                f"release/{rg_or_rel_id}",
                {"inc": "recordings+isrcs+artist-credits+media+release-groups"},
            )
            return map_release_album(direct).model_dump(mode="json")

        raw = await cached(f"mb:album:{rg_or_rel_id}", ALBUM_TTL_S, produce)
        return CatalogAlbum.model_validate(raw)

    async def get_track(self, recording_id: str) -> CatalogTrack:
        async def produce() -> dict[str, object]:
            raw = await self._get(
                f"recording/{recording_id}",
                {"inc": "releases+release-groups+artist-credits+isrcs"},
            )
            return map_recording(raw).model_dump(mode="json")

        raw = await cached(f"mb:track:{recording_id}", ALBUM_TTL_S, produce)
        return CatalogTrack.model_validate(raw)

    async def editions(self, artist: str, album: str, tracks: int, upc: str | None = None) -> list[dict[str, object]]:
        async def read() -> list[dict[str, object]]:
            title = f'release:"{_esc(album)}" AND artist:"{_esc(artist)}" AND tracks:{tracks}'
            query = f'({title}) OR barcode:"{_esc(upc)}"' if upc else title
            found = _as_dicts((await self._search("release", query, 8)).get("releases"))
            found.sort(key=lambda item: (item.get("barcode") != upc or not upc, -_as_score(item.get("score"))))
            out: list[dict[str, object]] = []
            for item in [r for r in found if r.get("status") == "Official"][:4]:
                item_id = _as_str(item.get("id"))
                if not item_id:
                    continue
                out.append(
                    await self._get(
                        f"release/{item_id}",
                        {"inc": "recordings+isrcs+artist-credits+release-groups"},
                    )
                )
            return out

        return await cached(_key("mb:editions", artist, album, tracks, upc), TTL_S, read)
