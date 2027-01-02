"""Additional lyrics providers: Yandex Music, Spicy Lyrics, Kugou, Musixmatch, Genius.

Split out of `app.lyrics.providers` so each module stays compact and easy to audit.
Every provider takes a `Query` and returns `Found | None`, never raising for ordinary misses or missing optional keys.
"""

from __future__ import annotations

import base64
import html
import logging
import re
import time
import uuid
import xml.etree.ElementTree as ET
import zlib
from urllib.parse import quote

import httpx
from rapidfuzz import fuzz
from selectolax.lexbor import LexborHTMLParser

from app.catalog import yandex
from app.catalog.ym import YandexError
from app.config import get_settings
from app.identity.recordings import ROUNDING_S, SAME_RECORDING_S, Recording, compare
from app.lyrics import parse
from app.lyrics.base import UA, Found, Query, make_found
from app.matching.normalize import normalize_artist
from app.net import make_client
from app.providers.yandex import plus_token

log = logging.getLogger(__name__)

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
}
_KRC_KEY = bytes([64, 71, 97, 119, 94, 50, 116, 71, 81, 54, 49, 45, 206, 210, 110, 105])
_UNICODE_SPACES = re.compile(r"[\u00a0\u2000-\u200b\u202f\u205f\u3000]")
_GENIUS_SECTION_RE = re.compile(r"^\s*\[[^\]]{1,80}\]\s*$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_BLANK_RE = re.compile(r"\n{3,}")

_MXM_BASE = "https://apic.musixmatch.com/ws/1.1"
_MXM_APP_ID = "android-player-v1.0"
_mxm_anon_token: str | None = None
_mxm_anon_at: float = 0.0
_MXM_TOKEN_TTL_S = 1800.0


def _same_song(q: Query, name: str, artists: list[str], duration_ms: int | None) -> bool:
    """Strict artist + title + duration verification shared across search-based lyrics sources."""
    evidence = compare(
        q.recording(),
        Recording(name, tuple(artists), duration=duration_ms / 1000 if duration_ms else None),
        tolerance=SAME_RECORDING_S,
    )
    if evidence.conflicts or (q.versioned() and not evidence.title_matches):
        return False
    if fuzz.token_set_ratio(q.title.casefold(), (name or "").casefold()) < 85:
        return False
    want = normalize_artist(q.artist)
    for a in artists:
        got = normalize_artist(a)
        if fuzz.ratio(want.text, got.text) >= 80 or (want.latin and got.latin and fuzz.ratio(want.latin, got.latin) >= 80):
            return True
    return bool(
        q.duration_s
        and duration_ms
        and abs(duration_ms / 1000 - q.duration_s) <= ROUNDING_S
        and fuzz.ratio(q.title.casefold(), (name or "").casefold()) >= 95
    )


# --- Yandex Music -------------------------------------------------------------------------------------


async def from_yandex(q: Query) -> Found | None:
    """Yandex Music synced LRC (Musixmatch-backed) + plain fallback via connected Yandex Plus account."""
    found_tok = await plus_token()
    if found_tok is None:
        return None
    acc_id, token = found_tok
    client = yandex.yandex_client(token, acc_id)

    track_id = q.yandex_id
    if not track_id:
        text = " ".join(f"{q.artist} {q.title}".split())
        if not text:
            return None
        try:
            res = await client.search(text, type_="track")
        except YandexError as e:
            log.debug("lyrics: yandex search failed: %r", e)
            return None
        tracks = res.tracks.results if res is not None and res.tracks is not None else []
        for t in tracks[:8]:
            row = yandex.yandex_track_row(t)
            if not row or not row.get("id"):
                continue
            dur_ms = int(row["duration_s"] * 1000) if row.get("duration_s") else None
            if _same_song(q, row["title"], row["artists"] or [row["artist"]], dur_ms):
                track_id = str(row["id"])
                break
        if not track_id:
            return None

    for fmt in ("LRC", "TEXT"):
        try:
            info = await client.tracks_lyrics(track_id, fmt=fmt)
        except YandexError as e:
            if e.kind == "not_found":
                continue
            raise
        dl_url = getattr(info, "download_url", None)
        if not dl_url:
            continue
        body = (await client.download_text(dl_url)).strip()
        if not body:
            continue
        if fmt == "LRC" and parse.has_timestamps(body):
            lines = parse.parse_lrc(body)
            if lines:
                return make_found("yandex", lines=lines)
        return make_found("yandex", plain=body)

    try:
        sup = await client.tracks_supplement(track_id)
    except YandexError as e:
        if e.kind == "not_found":
            return None
        raise
    full = getattr(getattr(sup, "lyrics", None), "full_lyrics", None)
    return make_found("yandex", plain=str(full)) if full else None


# --- Spicy Lyrics (Official Developer API) ------------------------------------------------------------


async def from_spicylyrics(q: Query) -> Found | None:
    """Spicy Lyrics official Developer API (`developers.spicylyrics.org`, requires `SPICY_LYRICS_API_KEY`)."""
    api_key = get_settings().spicy_lyrics_api_key.strip()
    if not api_key:
        return None
    ident = q.spotify_id or (q.isrc.upper() if q.isrc else None)
    if not ident:
        return None
    headers = {"Authorization": f"Bearer {api_key}", "User-Agent": UA, "Accept": "application/json"}
    async with make_client(headers=headers, timeout=20) as c:
        r = await c.get(f"https://api.spicylyrics.org/v1/lyrics/{quote(ident, safe='')}")
    if r.status_code in (404, 204):
        return None
    r.raise_for_status()
    payload = r.json()
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        payload = payload["data"]
    lines, plain = parse.parse_spicy(payload)
    return make_found("spicylyrics", lines=lines, plain=plain)


# --- Kugou (KRC word-synced karaoke) ------------------------------------------------------------------


def _decode_krc(b64_content: str) -> str:
    raw = base64.b64decode(b64_content)
    if len(raw) <= 4 or raw[:4] != b"krc1":
        return raw.decode("utf-8", errors="replace")
    xored = bytes(b ^ _KRC_KEY[i % 16] for i, b in enumerate(raw[4:]))
    return zlib.decompress(xored).decode("utf-8", errors="replace")


async def from_kugou(q: Query) -> Found | None:
    """Kugou Music KRC word-by-word karaoke lyrics (no key)."""
    keyword = " ".join(f"{q.artist} - {q.title}".split())
    params: dict[str, str | int] = {"ver": 1, "man": "yes", "client": "mobi", "keyword": keyword}
    if q.duration_s:
        params["duration"] = q.duration_s * 1000
    async with make_client(headers={"User-Agent": UA}, timeout=8, http2=False) as c:
        r = await c.get("https://krcs.kugou.com/search", params=params)
        r.raise_for_status()
        candidates = (r.json() or {}).get("candidates") or []
        picked = None
        for cand in candidates[:8]:
            if not isinstance(cand, dict) or not cand.get("id") or not cand.get("accesskey"):
                continue
            singer = str(cand.get("singer") or "")
            song = str(cand.get("song") or "")
            dur_ms = cand.get("duration") if isinstance(cand.get("duration"), int) else None
            artists = [a.strip() for a in re.split(r"[,、/&]", singer) if a.strip()] or [singer]
            if _same_song(q, song, artists, dur_ms):
                picked = cand
                break
        if picked is None:
            return None
        dl = await c.get(
            "https://lyrics.kugou.com/download",
            params={"ver": 1, "client": "pc", "id": picked["id"], "accesskey": picked["accesskey"],
                    "fmt": "krc", "charset": "utf8"},
        )
        dl.raise_for_status()
        content = (dl.json() or {}).get("content")
    if not content:
        return None
    try:
        decoded = _decode_krc(str(content))
    except (ValueError, zlib.error) as e:
        log.debug("lyrics: kugou krc decode failed: %r", e)
        return None
    lines = parse.parse_krc(decoded)
    return make_found("kugou", lines=lines)


# --- Musixmatch ---------------------------------------------------------------------------------------


async def _musixmatch_token(c: httpx.AsyncClient, *, force_refresh: bool = False) -> str | None:
    global _mxm_anon_token, _mxm_anon_at
    configured = get_settings().musixmatch_token.strip()
    if configured:
        return configured
    if force_refresh:
        _mxm_anon_token = None
        _mxm_anon_at = 0.0
    now = time.monotonic()
    if _mxm_anon_token and now - _mxm_anon_at < _MXM_TOKEN_TTL_S:
        return _mxm_anon_token
    guid = str(uuid.uuid4())
    r = await c.get(
        f"{_MXM_BASE}/token.get",
        params={"app_id": _MXM_APP_ID, "t": int(time.time() * 1000)},
        headers={"Cookie": f"x-mxm-token-guid={guid}"},
    )
    if r.status_code != 200:
        return None
    tok = (((r.json() or {}).get("message") or {}).get("body") or {}).get("user_token")
    if not isinstance(tok, str) or not tok or tok.startswith("00000000") or "UpgradeOnly" in tok:
        return None
    _mxm_anon_token, _mxm_anon_at = tok, now
    return tok


async def from_musixmatch(q: Query) -> Found | None:
    """Musixmatch word-synced (richsync) + line-synced (subtitles) + plain lyrics."""
    global _mxm_anon_token, _mxm_anon_at
    headers = {"User-Agent": BROWSER_HEADERS["User-Agent"], "Accept": "application/json"}
    async with make_client(headers=headers, timeout=15, http2=False) as c:
        for attempt in range(2):
            token = await _musixmatch_token(c, force_refresh=attempt > 0)
            if not token:
                return None
            params: dict[str, str | int] = {
                "format": "json",
                "namespace": "lyrics_richsynched",
                "subtitle_format": "lrc",
                "app_id": _MXM_APP_ID,
                "usertoken": token,
                "q_artist": q.artist,
                "q_track": q.title,
            }
            if q.album:
                params["q_album"] = q.album
            if q.duration_s:
                params["q_duration"] = q.duration_s
            if q.isrc:
                params["track_isrc"] = q.isrc.upper()
            r = await c.get(f"{_MXM_BASE}/macro.subtitles.get", params=params)
            if r.status_code in (401, 403):
                _mxm_anon_token, _mxm_anon_at = None, 0.0
                continue
            if r.status_code != 200:
                return None
            msg = (r.json() or {}).get("message") or {}
            header_status = (msg.get("header") or {}).get("status_code")
            if header_status in (401, 403):
                _mxm_anon_token, _mxm_anon_at = None, 0.0
                continue
            if header_status not in (None, 200):
                return None
            calls = ((msg.get("body") or {}).get("macro_calls")) or {}
            track_body = (((calls.get("matcher.track.get") or {}).get("message") or {}).get("body") or {}).get("track") or {}
            if track_body:
                if track_body.get("instrumental"):
                    return Found("musixmatch", instrumental=True)
                dur = track_body.get("track_length")
                dur_ms = int(dur * 1000) if isinstance(dur, (int, float)) and dur > 0 else None
                if not _same_song(q, str(track_body.get("track_name") or ""), [str(track_body.get("artist_name") or "")], dur_ms):
                    return None
                # Try word-level richsync if the track has it
                if track_body.get("has_richsync") and track_body.get("commontrack_id"):
                    rr = await c.get(
                        f"{_MXM_BASE}/track.richsync.get",
                        params={
                            "format": "json",
                            "app_id": _MXM_APP_ID,
                            "usertoken": token,
                            "commontrack_id": track_body["commontrack_id"],
                        },
                    )
                    if rr.status_code == 200:
                        rb = ((((rr.json() or {}).get("message") or {}).get("body") or {}).get("richsync") or {}).get("richsync_body")
                        if rb and (lines := parse.parse_musixmatch_richsync(rb)):
                            return make_found("musixmatch", lines=lines)

            sub_body = ((((calls.get("track.subtitles.get") or {}).get("message") or {}).get("body") or {}).get("subtitle_list") or [])
            if sub_body and isinstance(sub_body[0], dict):
                sub_txt = ((sub_body[0].get("subtitle") or {}).get("subtitle_body") or "").strip()
                if sub_txt and (lines := parse.parse_lrc(sub_txt)):
                    return make_found("musixmatch", lines=lines)

            lyr_body = (((calls.get("track.lyrics.get") or {}).get("message") or {}).get("body") or {}).get("lyrics") or {}
            plain = str(lyr_body.get("lyrics_body") or "").strip()
            if plain:
                # Strip Musixmatch free-tier disclaimer footer if present
                plain = plain.split("******* This Lyrics is NOT", 1)[0].strip()
                return make_found("musixmatch", plain=plain)
            return None
    return None


# --- Genius -------------------------------------------------------------------------------------------


def _clean_genius_html(html_text: str) -> str:
    tree = LexborHTMLParser(html_text)
    blocks = tree.css('[data-lyrics-container="true"]')
    if not blocks:
        return ""
    parts: list[str] = []
    for block in blocks:
        for ex in block.css('[data-exclude-from-selection="true"]'):
            ex.decompose()
        for br in block.css("br"):
            br.replace_with("\n")
        parts.append(html.unescape(_HTML_TAG_RE.sub("", block.html or "")))
    raw = _UNICODE_SPACES.sub(" ", "\n".join(parts)).replace("\r\n", "\n")
    cleaned_lines: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if _GENIUS_SECTION_RE.match(s):
            continue
        cleaned_lines.append(s)
    text = _MULTI_BLANK_RE.sub("\n\n", "\n".join(cleaned_lines)).strip()
    return text


_PAREN_RE = re.compile(r"\s*\([^)]*\)")
_GENIUS_SKIP_ARTISTS = ("genius romanizations", "genius translations", "genius english translations", "genius russian translations")


def _genius_matches(q: Query, res: dict[str, object]) -> bool:
    title = str(res.get("title") or res.get("title_with_featured") or "").strip()
    primary = res.get("primary_artist")
    primary_name = primary.get("name") if isinstance(primary, dict) else None
    artist_str = str(res.get("artist_names") or primary_name or "").strip()
    if not title or not artist_str:
        return False
    if artist_str.casefold() in _GENIUS_SKIP_ARTISTS:
        return False
    # Genius appends English translations/transliterations in parens: "КИНО (KINO)", "Группа крови (Blood Type)"
    clean_title = _PAREN_RE.sub("", title).strip() or title
    artists_raw = [a.strip() for a in re.split(r"(?:,|&|\band\b|\bft\.?\b|\bfeat\.?\b|\bx\b)", artist_str, flags=re.I) if a.strip()]
    artists = list(dict.fromkeys([*artists_raw, *(_PAREN_RE.sub("", a).strip() for a in artists_raw if "(" in a)]))
    evidence = compare(q.recording(), Recording(clean_title, tuple(artists or [artist_str])), tolerance=SAME_RECORDING_S)
    if evidence.conflicts or (q.versioned() and not evidence.title_matches):
        return False
    if max(
        fuzz.token_set_ratio(q.title.casefold(), title.casefold()),
        fuzz.token_set_ratio(q.title.casefold(), clean_title.casefold()),
    ) < 85:
        return False
    want = normalize_artist(q.artist)
    for cand in [artist_str, _PAREN_RE.sub("", artist_str).strip(), *artists]:
        if not cand:
            continue
        got = normalize_artist(cand)
        if fuzz.ratio(want.text, got.text) >= 80 or (want.latin and got.latin and fuzz.ratio(want.latin, got.latin) >= 80):
            return True
    return False


async def from_genius(q: Query) -> Found | None:
    """Genius plain lyrics (strong on Russian, underground, and uncensored tracks; GPU aligns to karaoke)."""
    query = " ".join(f"{q.artist} {q.title}".split())
    if not query:
        return None
    async with make_client(headers=BROWSER_HEADERS, timeout=15, http2=False) as c:
        r = await c.get("https://genius.com/api/search/song", params={"per_page": 5, "q": query})
        if r.status_code != 200:
            return None
        sections = ((r.json() or {}).get("response") or {}).get("sections") or []
        hits = [
            h["result"]
            for sec in sections
            for h in sec.get("hits") or []
            if h.get("type") == "song" and isinstance(h.get("result"), dict)
        ]
        picked = next((h for h in hits if _genius_matches(q, h)), None)
        if picked is None or not picked.get("url"):
            return None
        page = await c.get(str(picked["url"]))
        if page.status_code != 200:
            return None
    text = _clean_genius_html(page.text)
    return make_found("genius", plain=text)


# --- AMLL TTML DB (open-source community TTML karaoke) --------------------------------------------------

_AMLL_SPOTIFY_URL = "https://raw.githubusercontent.com/amll-dev/amll-ttml-db/main/spotify-lyrics/{sid}.ttml"


def _ttml_meta_isrc(xml_text: str) -> str | None:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1] if "}" in el.tag else el.tag
        if tag == "meta" and (el.attrib.get("key") or "").strip().lower() == "isrc":
            val = (el.attrib.get("value") or "").strip().upper()
            if val:
                return val
    return None


async def from_amll_ttml(q: Query) -> Found | None:
    """Open-source `amll-dev/amll-ttml-db` raw GitHub lookup by confirmed Spotify track ID."""
    if not q.spotify_id:
        return None
    url = _AMLL_SPOTIFY_URL.format(sid=quote(q.spotify_id.strip(), safe=""))
    async with make_client(headers={"User-Agent": UA}, timeout=6.0) as c:
        r = await c.get(url, timeout=httpx.Timeout(6.0, connect=4.0))
    if r.status_code in (404, 204):
        return None
    r.raise_for_status()
    xml_text = r.text
    if not xml_text.strip():
        return None
    if q.isrc:
        meta_isrc = _ttml_meta_isrc(xml_text)
        if meta_isrc and meta_isrc != q.isrc.strip().upper():
            return None
    lines = parse.parse_ttml(xml_text)
    return make_found("amll_ttml", lines=lines)


async def source_unavailability() -> dict[str, str]:
    """Map of optional lyrics source id -> reason it is unavailable right now (for settings & checks)."""
    reasons: dict[str, str] = {}
    cfg = get_settings()
    if not cfg.spicy_lyrics_api_key.strip():
        reasons["spicylyrics"] = "нужен ключ SPICY_LYRICS_API_KEY"
    if await plus_token() is None:
        reasons["yandex"] = "нет аккаунта Яндекса с Плюсом"
    return reasons
