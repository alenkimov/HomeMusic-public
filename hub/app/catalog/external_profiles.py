"""Verified external artist profile links (YouTube Music, SoundCloud) shown on an artist's page.

Unlike full catalogs (`sp`, `am`, `dz`, `ym`), these profiles do not merge into the artist's discography: they give
one-click links to the artist's official YouTube Music channel and SoundCloud page, verified against the artist's
known songs and releases (`banners.theirs`) so namesake or fan accounts are never attached.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Protocol

import httpx

from app.catalog.cache import cache_delete, cache_get, cache_set
from app.catalog.models import CatalogArtist
from app.catalog.schemas import ArtistSourceOut
from app.config import get_settings
from app.errors import EXTERNAL_ERRORS
from app.library.artists import key as artist_key
from app.matching.normalize import normalize_title
from app.mixes.sources import YTM_API_URL, _runs_text, _ytm_headers, ytm_client_version
from app.net import make_client

log = logging.getLogger(__name__)

YTM_BROWSE_URL = "https://music.youtube.com/youtubei/v1/browse?prettyPrint=false"
ARTISTS_PARAMS = "EgWKAQIgAWoMEA4QChADEAQQCRAF"  # the «Artists» filter of the search
TRIED = 3  # pages of that very name looked at

PROFILE_TTL_S = 30 * 86400
MISS_TTL_S = 7 * 86400
SC_CID_KEY = "sc:client-id"
SC_CID_TTL_S = 7 * 86400
SC_API = "https://api-v2.soundcloud.com"
_SC_SCRIPT_RE = re.compile(r'https://a-v2\.sndcdn\.com/assets/[^"]+\.js')
_SC_CID_RE = re.compile(r'client_id\s*[:=]\s*["\']([A-Za-z0-9]{24,40})["\']')
_sc_lock = asyncio.Lock()
_sc_mem_cid: str | None = None


class _PicSelector(Protocol):
    def __call__(self, pics: list[dict]) -> dict | None: ...


def _walk(data: Any, key: str) -> list[dict]:
    out: list[dict] = []
    stack = [data]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if isinstance(row := cur.get(key), dict):
                out.append(row)
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))
    return out


def _first_text(row: dict) -> str:
    cols = row.get("flexColumns") or []
    return _runs_text(((cols[0] if cols else {}).get("musicResponsiveListItemFlexColumnRenderer") or {}).get("text"))


def artists_found(body: Any) -> list[tuple[str, str]]:
    """(name, the id of its page) of the artists a search answered, in its order."""
    out = []
    for row in _walk(body, "musicResponsiveListItemRenderer"):
        bid = ((row.get("navigationEndpoint") or {}).get("browseEndpoint") or {}).get("browseId")
        if bid and str(bid).startswith("UC"):
            out.append((_first_text(row), bid))
    return out


def page_of(body: Any) -> tuple[str, list[dict], set[str]]:
    """(the name over an artist's page, the sizes of its wide picture, the names of the songs and releases on it)."""
    header = next(iter((body.get("header") or {}).values()), {}) if isinstance(body, dict) else {}
    header = header if isinstance(header, dict) else {}
    pics = (((header.get("thumbnail") or {}).get("musicThumbnailRenderer") or {}).get("thumbnail") or {}).get("thumbnails") or []
    names = {normalize_title(t).text for row in _walk(body, "musicResponsiveListItemRenderer") if (t := _first_text(row))}
    names |= {normalize_title(t).text for row in _walk(body, "musicTwoRowItemRenderer") if (t := _runs_text(row.get("title")))}
    return _runs_text(header.get("title")), [p for p in pics if p.get("url") and p.get("width")], names - {""}


def theirs(known: set[str], on_page: set[str]) -> bool:
    """Something of the artist's is on the page: a name of the catalog and a name of the page are one, or one is
    the other with more said — YouTube Music writes «プシ (Psi)» where the catalog has «Psi», «My Level (Egotrip)»
    where it has «Egotrip». A word of one or two letters alone proves nothing."""
    words = [set(x.split()) for x in on_page]
    for k in known:
        kw = set(k.split())
        if len(k.replace(" ", "")) < 3:
            continue
        if any(w and (kw <= w or (w <= kw and len("".join(w)) >= 3)) for w in words):
            return True
    return False


async def find_ytm_channel(
    artist: CatalogArtist,
    titles: list[str],
    *,
    client: httpx.AsyncClient,
    raise_on_empty: bool = False,
    pick_pic: _PicSelector | None = None,
) -> tuple[str, str, dict | None] | None:
    """Search YouTube Music and return `(channel_id, channel_name, selected_pic)` for the verified artist."""
    want = artist_key(artist.name)
    known = {normalize_title(t).text for t in titles} - {""}
    version = ytm_client_version()
    ctx: dict[str, object] = {"context": {"client": {"clientName": "WEB_REMIX", "clientVersion": version, "hl": "en"}}}
    r = await client.post(
        YTM_API_URL,
        headers=_ytm_headers(version),
        json={**ctx, "query": artist.name, "params": ARTISTS_PARAMS},
    )
    r.raise_for_status()
    found = artists_found(r.json())
    if raise_on_empty and not found:  # not «nobody of that name» but no answer at all: asked again, not kept as «none»
        raise RuntimeError("YouTube Music named no artists")
    same = [bid for name, bid in found if artist_key(name) == want][:TRIED]
    for bid in same:
        b = await client.post(YTM_BROWSE_URL, headers=_ytm_headers(version), json={**ctx, "browseId": bid})
        b.raise_for_status()
        name, pics, songs = page_of(b.json())
        if artist_key(name) != want or (known and not theirs(known, songs)):
            continue  # a namesake's page
        pic = pick_pic(pics) if pick_pic is not None else None
        if pick_pic is not None and pic is None:
            continue
        return bid, name or artist.name, pic
    return None


async def remember_ytm(artist_ref: str, channel_id: str, name: str) -> ArtistSourceOut:
    """Persist a YouTube Music channel already verified by `banners.find` or `_find_ytm`."""
    out = ArtistSourceOut(
        service="ytm",
        ref=f"ytm:{channel_id}",
        name=name,
        url=f"https://music.youtube.com/channel/{channel_id}",
    )
    await cache_set(f"ext:ytm:{artist_ref}", out.model_dump(mode="json"), PROFILE_TTL_S)
    return out


async def _find_ytm(artist: CatalogArtist, titles: list[str]) -> ArtistSourceOut | None:
    key = f"ext:ytm:{artist.ref}"
    cached = await cache_get(key)
    if cached is not None:
        return ArtistSourceOut.model_validate(cached) if cached else None
    try:
        async with make_client(timeout=10) as c:
            hit = await find_ytm_channel(artist, titles, client=c)
    except (*EXTERNAL_ERRORS, ValueError, KeyError, RuntimeError) as e:
        log.info("external ytm profile for %s (%r) unavailable: %r", artist.ref, artist.name, e)
        return None
    if hit is not None:
        bid, name, _ = hit
        return await remember_ytm(artist.ref, bid, name)
    await cache_set(key, {}, MISS_TTL_S)
    return None


async def _sc_client_id(*, refresh: bool = False) -> str | None:
    global _sc_mem_cid
    if not refresh and _sc_mem_cid:
        return _sc_mem_cid
    async with _sc_lock:
        if not refresh and _sc_mem_cid:
            return _sc_mem_cid
        if not refresh and (saved := await cache_get(SC_CID_KEY)):
            _sc_mem_cid = str(saved)
            return _sc_mem_cid
        if refresh:
            _sc_mem_cid = None
            await cache_delete(SC_CID_KEY)
        try:
            async with make_client(timeout=10) as c:
                r = await c.get("https://soundcloud.com")
                r.raise_for_status()
                for script in reversed(_SC_SCRIPT_RE.findall(r.text)[-6:]):
                    js = await c.get(script)
                    if js.status_code != 200:
                        continue
                    if m := _SC_CID_RE.search(js.text):
                        _sc_mem_cid = m.group(1)
                        await cache_set(SC_CID_KEY, _sc_mem_cid, SC_CID_TTL_S)
                        return _sc_mem_cid
        except (*EXTERNAL_ERRORS, ValueError) as e:
            log.info("SoundCloud client_id extraction failed: %r", e)
        return None


async def _sc_get(path: str, params: dict[str, str | int]) -> dict[str, object] | None:
    for attempt in range(2):
        cid = await _sc_client_id(refresh=attempt > 0)
        if not cid:
            return None
        async with make_client(timeout=10) as c:
            r = await c.get(f"{SC_API}/{path.lstrip('/')}", params={**params, "client_id": cid})
        if r.status_code in (401, 403) and attempt == 0:
            continue
        if r.status_code != 200:
            return None
        data = r.json()
        return data if isinstance(data, dict) else None
    return None


async def _find_soundcloud(artist: CatalogArtist, titles: list[str]) -> ArtistSourceOut | None:
    key = f"ext:sc:{artist.ref}"
    cached = await cache_get(key)
    if cached is not None:
        return ArtistSourceOut.model_validate(cached) if cached else None
    want = artist_key(artist.name)
    known = {normalize_title(t).text for t in titles} - {""}
    try:
        data = await _sc_get("search/users", {"q": artist.name, "limit": 6})
        if data is None:
            return None
        users = data.get("collection")
        if not isinstance(users, list):
            return None
        candidates = [
            u for u in users if isinstance(u, dict) and u.get("id") and u.get("permalink_url")
            and (artist_key(str(u.get("username") or "")) == want or artist_key(str(u.get("permalink") or "")) == want)
            and isinstance(tc := u.get("track_count"), int) and tc > 0
        ][:3]
        for u in candidates:
            if known:
                tr = await _sc_get(f"users/{u['id']}/tracks", {"limit": 15})
                raw_items = (tr or {}).get("collection")
                items = raw_items if isinstance(raw_items, list) else []
                sc_titles = {normalize_title(str(item.get("title") or "")).text for item in items if isinstance(item, dict)} - {""}
                if not theirs(known, sc_titles):
                    continue
            else:
                fc = u.get("followers_count")
                if not u.get("verified") and (not isinstance(fc, int) or fc < 1000):
                    continue
            out = ArtistSourceOut(
                service="soundcloud", ref=f"sc:{u['id']}", name=str(u.get("username") or artist.name),
                picture_url=u.get("avatar_url") if isinstance(u.get("avatar_url"), str) else None,
                followers=u.get("followers_count") if isinstance(u.get("followers_count"), int) else None,
                url=str(u["permalink_url"]),
            )
            await cache_set(key, out.model_dump(mode="json"), PROFILE_TTL_S)
            return out
    except (*EXTERNAL_ERRORS, ValueError, KeyError, RuntimeError) as e:
        log.info("external soundcloud profile for %s (%r) unavailable: %r", artist.ref, artist.name, e)
        return None
    await cache_set(key, {}, MISS_TTL_S)
    return None


async def links_for(artist: CatalogArtist, titles: list[str], *, wait_s: float = 2.5) -> list[ArtistSourceOut]:
    """Verified YouTube Music and SoundCloud profile links for an artist, bounded by `wait_s`."""
    if not get_settings().external_artist_links or not artist.name.strip():
        return []
    try:
        async with asyncio.timeout(wait_s):
            found = await asyncio.gather(_find_ytm(artist, titles), _find_soundcloud(artist, titles), return_exceptions=True)
    except TimeoutError:
        return []
    return [item for item in found if isinstance(item, ArtistSourceOut)]
