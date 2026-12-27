"""Apple Music as a catalog (`amp-api.music.apple.com`, no Apple Developer account or paid key).

A record is `"am:<id>"`. The public web player at `music.apple.com` ships a MusicKit developer JWT in its main JS
bundle (rotated every few months); the Hub reads and caches that token, refreshing it automatically on 401/403.
Apple Music is never an audio provider — it supplies clean artist profiles, discographies, ISRC, UPC, genres,
explicit flags and high-resolution artwork (`mzstatic.com`).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from contextlib import suppress
from datetime import date

import httpx

from app.catalog.cache import cache_delete, cache_get, cache_set, cached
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
from app.errors import ExternalError
from app.library.artists import key as artist_key
from app.net import RateLimiter, make_client

log = logging.getLogger(__name__)

SOURCE = "am"
STOREFRONT = "us"
BASE = f"https://amp-api.music.apple.com/v1/catalog/{STOREFRONT}"
WEB_URL = f"https://music.apple.com/{STOREFRONT}/browse"
TOKEN_KEY = "am:web-token"
TOKEN_TTL_S = 7 * 86400
SEARCH_TTL_S = 86400
ARTIST_TTL_S = 86400
TTL_S = 7 * 86400
ALBUM_PAGES = 5
ALBUMS_PAGE = 100
_SCRIPT_RE = re.compile(r'src="(/assets/index[^"]+\.js)"')
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9\-_]{20,}\.eyJ[A-Za-z0-9\-_]{20,}\.[A-Za-z0-9\-_]{20,}")
_KIND_SUFFIX_RE = re.compile(r"\s+-\s+(Single|EP)$", re.IGNORECASE)
_ALBUM_URL_RE = re.compile(r"/album/(?:[^/?#]+/)?(\d+)")
_HEADERS = {
    "Origin": "https://music.apple.com",
    "Referer": "https://music.apple.com/",
}
type JsonMap = dict[str, object]


class AppleMusicError(ExternalError):
    """Apple Music returned an unexpected response or token could not be read."""


def _as_map(val: object) -> JsonMap:
    return val if isinstance(val, dict) else {}


def _as_list(val: object) -> list[object]:
    return val if isinstance(val, list) else []


def _img(artwork: object, size: int) -> str | None:
    url = _as_map(artwork).get("url")
    if not isinstance(url, str) or not url:
        return None
    return url.replace("{w}", str(size)).replace("{h}", str(size))


def _released(raw: object) -> tuple[date | None, int | None]:
    text = str(raw or "").strip()
    if len(text) >= 10:
        with suppress(ValueError):
            day = date.fromisoformat(text[:10])
            return day, day.year
    if len(text) >= 4 and text[:4].isdigit():
        return None, int(text[:4])
    return None, None


def _explicit(attrs: JsonMap) -> bool | None:
    rating = attrs.get("contentRating")
    if rating == "explicit":
        return True
    if rating == "clean":
        return False
    return None


def _genre(attrs: JsonMap) -> str | None:
    for g in _as_list(attrs.get("genreNames")):
        if isinstance(g, str) and g.strip() and g.strip().casefold() != "music":
            return g.strip()
    return None


def _clean_album_title(raw: str) -> tuple[str, RecordType | None]:
    m = _KIND_SUFFIX_RE.search(raw)
    if not m:
        return raw.strip(), None
    kind: RecordType = "ep" if m.group(1).lower() == "ep" else "single"
    return raw[:m.start()].strip() or raw.strip(), kind


def _record_type(attrs: JsonMap, suffix_kind: RecordType | None) -> RecordType:
    if attrs.get("isCompilation"):
        return "compile"
    if suffix_kind is not None:
        return suffix_kind
    if attrs.get("isSingle"):
        return "single"
    return "album"


def _is_musickit_jwt(token: str) -> bool:
    try:
        head_b64 = token.split(".")[0]
        head_b64 += "=" * (-len(head_b64) % 4)
        head = json.loads(base64.urlsafe_b64decode(head_b64))
        return isinstance(head, dict) and head.get("alg") == "ES256" and "kid" in head
    except (ValueError, KeyError, TypeError):
        return False


def _rel_rows(row: JsonMap, name: str) -> list[JsonMap]:
    data = _as_list(_as_map(_as_map(row.get("relationships")).get(name)).get("data"))
    return [item for item in data if isinstance(item, dict)]


def _rel_ids(row: JsonMap, name: str) -> list[str]:
    return [str(item["id"]) for item in _rel_rows(row, name) if item.get("id")]


def _rel_names(row: JsonMap, name: str) -> list[str]:
    return [str(attrs["name"]) for item in _rel_rows(row, name)
            if (attrs := _as_map(item.get("attributes"))).get("name")]


def artist_of(row: JsonMap) -> CatalogArtist:
    attrs = _as_map(row.get("attributes"))
    art = attrs.get("artwork")
    ident = str(row["id"])
    return CatalogArtist(
        ref=make_ref(SOURCE, ident), source=SOURCE, id=ident,
        name=str(attrs.get("name") or "").strip(),
        picture_url=_img(art, 1000), picture_small_url=_img(art, 250),
    )


def track_of(row: JsonMap, album: JsonMap | None = None) -> CatalogTrack | None:
    attrs = _as_map(row.get("attributes"))
    title = str(attrs.get("name") or "").strip()
    ident = str(row.get("id") or "")
    if not title or not ident:
        return None
    artist_name = str(attrs.get("artistName") or "").strip()
    artist_ids = _rel_ids(row, "artists")
    artist_names = _rel_names(row, "artists")
    if not artist_ids and album is not None:
        artist_ids = _rel_ids(album, "artists")
    album_ids = _rel_ids(row, "albums")
    album_id = str(album["id"]) if album is not None and album.get("id") else (album_ids[0] if album_ids else None)
    if not album_id and isinstance(url := attrs.get("url"), str):
        if m := _ALBUM_URL_RE.search(url):
            album_id = m.group(1)
    al_attrs = _as_map((album or {}).get("attributes"))
    raw_al_title = str(al_attrs.get("name") or attrs.get("albumName") or "").strip()
    al_title = _clean_album_title(raw_al_title)[0] if raw_al_title else None
    ms = attrs.get("durationInMillis")
    day, _ = _released(attrs.get("releaseDate") or al_attrs.get("releaseDate"))
    art = attrs.get("artwork") or al_attrs.get("artwork")
    previews = _as_list(attrs.get("previews"))
    preview_url = _as_map(previews[0]).get("url") if previews else None
    track_no = attrs.get("trackNumber")
    disc_no = attrs.get("discNumber")
    isrc = attrs.get("isrc")
    return CatalogTrack(
        ref=make_ref(SOURCE, ident), source=SOURCE, id=ident, title=title,
        artist=artist_names[0] if artist_names else artist_name,
        artists=artist_names or ([artist_name] if artist_name else []),
        artist_refs=[make_ref(SOURCE, i) for i in artist_ids] if artist_ids else [],
        artist_ref=make_ref(SOURCE, artist_ids[0]) if artist_ids else None,
        album_ref=make_ref(SOURCE, album_id) if album_id else None,
        album_title=al_title,
        album_artist=str(al_attrs.get("artistName") or "").strip() or None,
        duration_s=round(ms / 1000) if isinstance(ms, int | float) and ms > 0 else None,
        track_no=track_no if isinstance(track_no, int) else None,
        disc_no=disc_no if isinstance(disc_no, int) else None,
        isrc=isrc if isinstance(isrc, str) and isrc else None,
        explicit=_explicit(attrs),
        release_date=day,
        cover_url=_img(art, 1000), cover_small_url=_img(art, 250),
        preview_url=preview_url if isinstance(preview_url, str) else None,
    )


def album_of(row: JsonMap, tracks: list[CatalogTrack] | None = None,
             *, artist_ref: str | None = None) -> CatalogAlbum:
    attrs = _as_map(row.get("attributes"))
    ident = str(row["id"])
    raw_title = str(attrs.get("name") or "").strip()
    title, suffix_kind = _clean_album_title(raw_title)
    artist_name = str(attrs.get("artistName") or "").strip()
    artist_ids = _rel_ids(row, "artists")
    artist_names = _rel_names(row, "artists")
    if not artist_ref and artist_ids:
        artist_ref = make_ref(SOURCE, artist_ids[0])
    day, year = _released(attrs.get("releaseDate"))
    art = attrs.get("artwork")
    nb = attrs.get("trackCount")
    upc = attrs.get("upc")
    return CatalogAlbum(
        ref=make_ref(SOURCE, ident), source=SOURCE, id=ident, title=title,
        artist=artist_names[0] if artist_names else artist_name,
        artist_ref=artist_ref,
        artists=artist_names or ([artist_name] if artist_name else []),
        artist_refs=[make_ref(SOURCE, i) for i in artist_ids] if artist_ids else ([artist_ref] if artist_ref else []),
        record_type=_record_type(attrs, suffix_kind),
        release_date=day, year=year,
        cover_url=_img(art, 1000), cover_small_url=_img(art, 250),
        nb_tracks=nb if isinstance(nb, int) else (len(tracks) if tracks else None),
        upc=upc if isinstance(upc, str) and upc else None,
        explicit=_explicit(attrs),
        genre=_genre(attrs),
        tracks=tracks,
    )


class AppleMusicCatalog:
    """Async Apple Music `amp-api` catalog client with automatic web-bundle JWT extraction."""

    def __init__(self, *, client: httpx.AsyncClient | None = None) -> None:
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(4.0)
        self._sem = asyncio.Semaphore(4)
        self._token_lock = asyncio.Lock()
        self._mem_token: str | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = make_client(timeout=15, http2=False)
            self._owns_client = True
        return self._client

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def _fetch_token(self) -> str:
        c = self._http()
        r = await c.get(WEB_URL)
        r.raise_for_status()
        scripts = _SCRIPT_RE.findall(r.text)
        for path in scripts[:3]:
            js = await c.get(f"https://music.apple.com{path}")
            js.raise_for_status()
            tokens = _JWT_RE.findall(js.text)
            for tok in tokens:
                if _is_musickit_jwt(tok):
                    return tok
            if tokens:
                return tokens[0]
        raise AppleMusicError("Apple Music web developer token not found in bundle")

    async def _token(self, *, refresh: bool = False) -> str:
        if not refresh and self._mem_token:
            return self._mem_token
        async with self._token_lock:
            if not refresh and self._mem_token:
                return self._mem_token
            if not refresh and (saved := await cache_get(TOKEN_KEY)):
                self._mem_token = str(saved)
                return self._mem_token
            if refresh:
                self._mem_token = None
                await cache_delete(TOKEN_KEY)
            tok = await self._fetch_token()
            self._mem_token = tok
            await cache_set(TOKEN_KEY, tok, TOKEN_TTL_S)
            return tok

    async def _get(self, path: str, params: dict[str, str | int] | None = None) -> JsonMap:
        url = path if path.startswith("https://") else f"{BASE}/{path.lstrip('/')}"
        for attempt in range(2):
            tok = await self._token(refresh=attempt > 0)
            async with self._sem:
                await self._limiter.wait()
                r = await self._http().get(url, params=params, headers={**_HEADERS, "Authorization": f"Bearer {tok}"})
            if r.status_code in (401, 403) and attempt == 0:
                log.info("Apple Music token rejected (%s), refreshing", r.status_code)
                continue
            if r.status_code == 404:
                raise CatalogNotFound(path)
            if r.status_code >= 400:
                raise AppleMusicError(f"Apple Music HTTP {r.status_code}")
            data = r.json()
            if not isinstance(data, dict):
                raise AppleMusicError("Apple Music returned non-object JSON")
            return data
        raise AppleMusicError("Apple Music authorization failed")

    async def search(self, q: str, *, kinds: tuple[str, ...] = ("artist", "album", "track"),
                     limit: int = 10) -> SearchResults:
        q = " ".join(q.split())
        if not q:
            return SearchResults()
        type_map = {"artist": "artists", "album": "albums", "track": "songs"}
        types = ",".join(type_map[k] for k in kinds if k in type_map)
        if not types:
            return SearchResults()
        lim = max(1, min(limit, 25))

        async def read() -> JsonMap:
            raw = await self._get("search", {"term": q, "types": types, "limit": lim})
            res = _as_map(raw.get("results"))
            artists = [artist_of(a) for a in _as_list(_as_map(res.get("artists")).get("data"))
                       if isinstance(a, dict) and _as_map(a.get("attributes")).get("name")]
            albums = [album_of(a) for a in _as_list(_as_map(res.get("albums")).get("data"))
                      if isinstance(a, dict) and _as_map(a.get("attributes")).get("name")]
            tracks = [t for s in _as_list(_as_map(res.get("songs")).get("data"))
                      if isinstance(s, dict) and (t := track_of(s)) is not None]
            return SearchResults(artists=artists, albums=albums, tracks=tracks).model_dump(mode="json")

        key = f"am:search:{types}:{lim}:{q.lower()}"
        return SearchResults.model_validate(await cached(key, SEARCH_TTL_S, read))

    async def search_tracks(self, artist: str, title: str, limit: int = 10) -> list[CatalogTrack]:
        return (await self.search(f"{artist} {title}", kinds=("track",), limit=limit)).tracks[:limit]

    async def find_artist(self, name: str) -> CatalogArtist | None:
        return next((a for a in (await self.search(name, kinds=("artist",), limit=10)).artists
                     if artist_key(a.name) == artist_key(name)), None)

    async def get_artist(self, artist_id: str | int) -> ArtistPage:
        artist_id = str(artist_id)

        async def read() -> JsonMap:
            raw = await self._get(f"artists/{artist_id}", {"views": "top-songs"})
            rows = [r for r in _as_list(raw.get("data")) if isinstance(r, dict)]
            if not rows:
                raise CatalogNotFound(artist_id)
            row = rows[0]
            artist = artist_of(row)
            top_raw = _as_list(_as_map(_as_map(row.get("views")).get("top-songs")).get("data"))
            top_tracks = [t for item in top_raw if isinstance(item, dict) and (t := track_of(item)) is not None]
            albums_raw: list[JsonMap] = []
            next_path: str | None = f"artists/{artist_id}/albums"
            next_params: dict[str, str | int] | None = {"limit": ALBUMS_PAGE}
            for _ in range(ALBUM_PAGES):
                if not next_path:
                    break
                page = await self._get(next_path, next_params)
                albums_raw.extend(item for item in _as_list(page.get("data")) if isinstance(item, dict))
                nxt = page.get("next")
                next_path = f"https://amp-api.music.apple.com{nxt}" if isinstance(nxt, str) and nxt.startswith("/") else None
                next_params = None
            releases = sorted(
                (album_of(a, artist_ref=artist.ref) for a in albums_raw if _as_map(a.get("attributes")).get("name")),
                key=lambda a: (a.release_date or date(a.year or 1, 1, 1)), reverse=True,
            )
            artist = artist.model_copy(update={"nb_albums": len(releases) or None})
            return ArtistPage(artist=artist, top_tracks=top_tracks, albums=releases).model_dump(mode="json")

        return ArtistPage.model_validate(await cached(f"am:artist:{artist_id}", ARTIST_TTL_S, read))

    async def get_album(self, album_id: str | int) -> CatalogAlbum:
        album_id = str(album_id)

        async def read() -> JsonMap:
            raw = await self._get(f"albums/{album_id}", {"include": "tracks,artists"})
            rows = [r for r in _as_list(raw.get("data")) if isinstance(r, dict)]
            if not rows:
                raise CatalogNotFound(album_id)
            row = rows[0]
            tracks = [t for item in _rel_rows(row, "tracks") if (t := track_of(item, row)) is not None]
            return album_of(row, tracks).model_dump(mode="json")

        return CatalogAlbum.model_validate(await cached(f"am:album:{album_id}", TTL_S, read))

    async def get_track(self, track_id: str | int) -> CatalogTrack:
        track_id = str(track_id)

        async def read() -> JsonMap:
            raw = await self._get(f"songs/{track_id}", {"include": "albums,artists"})
            rows = [r for r in _as_list(raw.get("data")) if isinstance(r, dict)]
            if not rows:
                raise CatalogNotFound(track_id)
            row = rows[0]
            album_rows = _rel_rows(row, "albums")
            track = track_of(row, album_rows[0] if album_rows else None)
            if track is None:
                raise CatalogNotFound(track_id)
            return track.model_dump(mode="json")

        return CatalogTrack.model_validate(await cached(f"am:track:{track_id}", TTL_S, read))
