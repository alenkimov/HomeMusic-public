"""Additional lyrics providers: Yandex Music, Spicy Lyrics, Spotify, Karalyr, Kugou, QQ Music, Musixmatch, Genius.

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
import zlib
from urllib.parse import quote

import httpx
from rapidfuzz import fuzz
from selectolax.lexbor import LexborHTMLParser
from sqlalchemy import select

from app import integrations, services
from app.catalog import spotify_session, yandex
from app.catalog.ym import YandexError
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.identity.recordings import ROUNDING_S, SAME_RECORDING_S, Recording, compare
from app.lyrics import parse
from app.lyrics.base import UA, Found, Query, make_found
from app.matching.normalize import normalize_artist
from app.models.integrations import IntegrationConnection as Conn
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
_QQ_CREDIT_PREFIX = re.compile(r"^\s*.+\s+-\s+.+$")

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


async def spotify_credential() -> str | None:
    """Any connected Spotify session credential: a shared one first, else the newest retained one."""
    async with session_scope() as s:
        rows = list(await s.scalars(
            select(Conn).where(
                Conn.provider == "spotify", Conn.state == "connected", Conn.retained.is_(True),
            ).order_by(Conn.shared.desc(), Conn.connected_at.desc(), Conn.id.desc())
        ))
        for row in rows:
            if secret := await integrations.credential(s, row.id):
                return secret
    return None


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


# --- Spotify color-lyrics -----------------------------------------------------------------------------


async def from_spotify(q: Query) -> Found | None:
    """Spotify official `color-lyrics` via a connected Spotify account in «Интеграции»."""
    secret = await spotify_credential()
    if not secret:
        return None
    track_id = q.spotify_id
    if not track_id:
        query_text = " ".join(f"{q.artist} {q.title}".split())
        if not query_text:
            return None
        searched_catalog = False
        if services.svc.spotify is not None:
            try:
                res = await services.svc.spotify.search(query_text, kinds=("track",), limit=6)
                searched_catalog = True
                for t in res.tracks:
                    if not t.id:
                        continue
                    dur_ms = t.duration_s * 1000 if t.duration_s else None
                    artists = t.artists or ([t.artist] if t.artist else [])
                    if _same_song(q, t.title, artists, dur_ms):
                        track_id = t.id
                        break
            except (*EXTERNAL_ERRORS, RuntimeError, ValueError, TypeError, KeyError) as e:
                log.debug("lyrics: spotify catalog search failed, falling back to session: %r", e)
        if not track_id and not searched_catalog:
            hits = await spotify_session.search_tracks(secret, query_text, limit=6)
            for h in hits:
                sid = h.get("spotify_id") or h.get("id")
                if not sid:
                    continue
                dur_ms = int(h["duration_s"] * 1000) if h.get("duration_s") else None
                artists = h.get("artists") or ([h["artist"]] if h.get("artist") else [])
                if _same_song(q, h.get("title") or "", artists, dur_ms):
                    track_id = str(sid)
                    break
        if not track_id:
            return None
    payload = await spotify_session.track_lyrics(secret, track_id)
    if not payload:
        return None
    lines, plain = parse.parse_spotify(payload)
    return make_found("spotify", lines=lines, plain=plain)


# --- Karalyr ------------------------------------------------------------------------------------------


async def from_karalyr(q: Query) -> Found | None:
    """Karalyr open karaoke database (LRCLIB-compatible API returning word-synced Enhanced LRC)."""
    if q.artist and q.title:
        params: dict[str, str | int] = {"artist_name": q.artist, "track_name": q.title}
    elif q.spotify_id:
        params = {"spotify_id": q.spotify_id}
    else:
        return None
    async with make_client(headers={"User-Agent": UA}, timeout=8, http2=False) as c:
        r = await c.get("https://karalyr.com/api/get", params=params)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    d = r.json() or {}
    track_name = d.get("trackName") or d.get("track_name") or d.get("name")
    artist_name = d.get("artistName") or d.get("artist_name")
    if track_name or artist_name:
        dur = d.get("duration")
        dur_ms = int(float(dur) * 1000) if isinstance(dur, (int, float)) and dur > 0 else None
        if not _same_song(q, str(track_name or q.title), [str(artist_name or q.artist)], dur_ms):
            return None
    if d.get("instrumental"):
        return Found("karalyr", instrumental=True)
    if synced := d.get("syncedLyrics"):
        lines = parse.parse_lrc(str(synced))
        if lines:
            return make_found("karalyr", lines=lines)
    return make_found("karalyr", plain=d.get("plainLyrics"))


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


# --- QQ Music -----------------------------------------------------------------------------------------


async def from_qqmusic(q: Query) -> Found | None:
    """QQ Music synced LRC lyrics (no key)."""
    headers = {"Referer": "https://y.qq.com/", "Accept": "application/json"}
    async with make_client(headers=headers, timeout=15, http2=False) as c:
        r = await c.get(
            "https://shc.y.qq.com/soso/fcgi-bin/client_search_cp",
            params={"w": f"{q.artist} {q.title}", "format": "json", "n": 8, "p": 1},
        )
        r.raise_for_status()
        songs = (((r.json() or {}).get("data") or {}).get("song") or {}).get("list") or []
        mid = None
        for song in songs:
            if not isinstance(song, dict):
                continue
            cand_mid = song.get("songmid") or song.get("mid")
            if not cand_mid:
                continue
            artists = [str(s.get("name") or "") for s in song.get("singer") or [] if isinstance(s, dict) and s.get("name")]
            interval = song.get("interval")
            dur_ms = int(interval * 1000) if isinstance(interval, (int, float)) and interval > 0 else None
            title = str(song.get("songname") or song.get("name") or "")
            if _same_song(q, title, artists, dur_ms):
                mid = str(cand_mid)
                break
        if not mid:
            return None
        raw_lrc = ""
        r2 = await c.get(
            "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg",
            params={"songmid": mid, "format": "json", "nobase64": 1},
        )
        if r2.status_code == 200:
            d2 = r2.json() or {}
            if d2.get("retcode", 0) == 0:
                raw_lrc = html.unescape(str(d2.get("lyric") or "")).strip()
        if not raw_lrc:
            r3 = await c.post(
                "https://u.y.qq.com/cgi-bin/musicu.fcg",
                json={
                    "comm": {"ct": 24, "cv": 0},
                    "req": {
                        "module": "music.musichallSong.PlayLyricInfo",
                        "method": "GetPlayLyricInfo",
                        "param": {"songMID": mid},
                    },
                },
            )
            r3.raise_for_status()
            encoded = (((r3.json() or {}).get("req") or {}).get("data") or {}).get("lyric") or ""
            if isinstance(encoded, str) and encoded:
                try:
                    raw_lrc = html.unescape(base64.b64decode(encoded).decode("utf-8", errors="replace")).strip()
                except ValueError as e:
                    log.debug("lyrics: qqmusic base64 decode failed: %r", e)
    if not raw_lrc:
        return None
    lines = parse.parse_lrc(raw_lrc)
    if lines and lines[0]["t"] == 0 and _QQ_CREDIT_PREFIX.match(lines[0]["text"]):
        lines = parse.drop_credits(lines[1:])
    return make_found("qqmusic", lines=lines) if lines else make_found("qqmusic", plain=raw_lrc)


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


async def source_unavailability() -> dict[str, str]:
    """Map of optional lyrics source id -> reason it is unavailable right now (for settings & checks)."""
    reasons: dict[str, str] = {}
    cfg = get_settings()
    if not cfg.spicy_lyrics_api_key.strip():
        reasons["spicylyrics"] = "нужен ключ SPICY_LYRICS_API_KEY"
    if await plus_token() is None:
        reasons["yandex"] = "нет аккаунта Яндекса с Плюсом"
    if await spotify_credential() is None:
        reasons["spotify"] = "нет подключённого аккаунта Spotify"
    return reasons
