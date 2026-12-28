"""Official YouTube music video discovery, Hub-cached HD 720p MP4 preparation, and thumbnail proxy."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import tempfile
import time
import warnings
from dataclasses import dataclass
from datetime import timedelta
from http.cookiejar import LoadError, MozillaCookieJar
from pathlib import Path

import httpx
import yt_dlp
from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from yt_dlp.utils import DownloadError, ExtractorError

from app import outbound, song_facts
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS, ServiceError
from app.lyrics.service import track_of
from app.matching.normalize import normalize_artist, normalize_title
from app.models.base import utcnow
from app.models.enrichment import MusicVideoCache, SongFactsCache
from app.models.library import Track
from app.net import make_client
from app.providers.ytdlp import BOT_MESSAGE, COOKIES_MESSAGE, RATE_MESSAGE, detect_js_runtimes
from app.providers.ytdlp_results import WATCH_URL, ytm_client_version, ytm_items
from app.proxy_manager import redact_proxy_url

log = logging.getLogger(__name__)

YOUTUBE_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{11}\Z")
FOUND_TTL = timedelta(days=90)
NONE_TTL = timedelta(days=14)
MAX_CLIPS_BYTES = 2_500 * 1024 * 1024
MIN_CLIP_BYTES = 32_768

YTM_API_URL = "https://music.youtube.com/youtubei/v1/search?prettyPrint=false"
YTM_VIDEOS_PARAMS = "EgWKAQIQAWoKEAkQBRAKEAMQBA=="
YOUTUBE_OEMBED_URL = "https://www.youtube.com/oembed"
ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
GENIUS_SEARCH_URL = "https://genius.com/api/search/song"
GENIUS_SONG_URL = "https://genius.com/api/songs/{song_id}"
THUMB_URLS = (
    "https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
    "https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
)
CLIP_FORMAT = (
    "bestvideo[height<=720][vcodec^=avc1][ext=mp4]+bestaudio[ext=m4a]"
    "/bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]"
    "/best[height<=720][ext=mp4]/18"
)

_PARENS_RE = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]\s*")
_DURATION_RE = re.compile(r"^\d+(?::\d{2}){1,2}$")
_ROW_TYPES = frozenset({"Song", "Video"})
_VIEWS_MARK_RE = re.compile(r"(?:views?|просмотр)", re.IGNORECASE)
_VIEWS_NUM_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*([kmbкм]?)", re.IGNORECASE)
_YT_URL_ID_RE = re.compile(
    r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/|v/))([A-Za-z0-9_-]{11})"
)
_TITLE_SPLIT_RE = re.compile(r"\s+[-—–]\s+")
_CHANNEL_NOISE_RE = re.compile(r"(?:\s*-\s*topic$|vevo$|\s+official$)", re.IGNORECASE)
_MV_TAG_RE = re.compile(
    r"\s*[\(\[]\s*(?:official\s+(?:music\s+|hd\s+)?video|music\s+video|4k(?:\s+upgrade)?|hd(?:\s+remaster)?|"
    r"официальный\s+клип|премьера\s+клипа|клип)\s*[\)\]]", re.IGNORECASE,
)
_MV_TAIL_RE = re.compile(
    r"\s*(?:\||/)\s*(?:official\s+(?:music\s+)?video|официальный\s+клип|премьера\s+клипа).*$", re.IGNORECASE,
)
_NON_CLIP_RE = re.compile(
    r"(?:\b(?:official\s+)?audio\b|lyric\s*video|\blyrics\b|текст\s+песни|караоке|\bkaraoke\b"
    r"|visualizer|визуалайзер|slowed|reverb|nightcore|sped\s*up|\b8d\b|reaction|реакция|\bcover\b|кавер"
    r"|instrumental|минус|guitar\s+tutorial|piano\s+tutorial|making\s+of|behind\s+the\s+scenes|\bteaser\b|\btrailer\b)",
    re.IGNORECASE,
)
_LIVE_CLIP_RE = re.compile(r"(?:\blive\b|концерт|\bconcert\b|\btour\b)", re.IGNORECASE)
_LIVE_TRACK_RE = re.compile(r"(?:\blive\b|концерт)", re.IGNORECASE)

_CLIP_DOWNLOAD_SEM = asyncio.Semaphore(2)
_INFLIGHT_CLIPS: dict[str, asyncio.Task[Path]] = {}


class ValidationError(ValueError):
    """Invalid music video identifier or request input."""


@dataclass(frozen=True, slots=True)
class MusicVideoInfo:
    found: bool
    youtube_id: str | None = None
    youtube_url: str | None = None
    title: str | None = None
    channel: str | None = None
    duration_s: int | None = None
    thumbnail_url: str | None = None
    stream_url: str | None = None
    ready: bool = False
    source: str | None = None


@dataclass(frozen=True, slots=True)
class _YtmVideo:
    video_id: str
    title: str
    channel: str
    duration_s: int | None
    views: int
    video_type: str
    thumbnail_url: str | None


@dataclass(frozen=True, slots=True)
class _ResolvedQuery:
    lookup_key: str
    track_id: int | None
    primary_artist: str
    eff_title: str
    base_title: str
    eff_duration_s: int | None
    cached: MusicVideoInfo | None
    facts_youtube_url: str | None


@dataclass(frozen=True, slots=True)
class _FoundClip:
    youtube_id: str
    title: str
    channel: str | None
    duration_s: int | None
    thumbnail_url: str | None
    source: str


def _as_dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def validate_youtube_id(youtube_id: str) -> str:
    if not YOUTUBE_ID_RE.fullmatch(youtube_id):
        raise ValidationError("Некорректный идентификатор видео")
    return youtube_id


def clips_dir() -> Path:
    return get_settings().staging_dir / "clips"


def clip_file_path(youtube_id: str) -> Path | None:
    vid = validate_youtube_id(youtube_id)
    path = clips_dir() / f"{vid}.mp4"
    try:
        if path.is_file() and path.stat().st_size > MIN_CLIP_BYTES:
            return path
    except OSError:
        return None
    return None


def is_clip_ready(youtube_id: str) -> bool:
    return clip_file_path(youtube_id) is not None


def is_non_clip_title(video_title: str, track_title: str) -> bool:
    """Reject audio uploads, lyric videos, live sets (unless track itself is live), covers, and edits."""
    if _NON_CLIP_RE.search(video_title):
        return True
    if _LIVE_CLIP_RE.search(video_title) and not _LIVE_TRACK_RE.search(track_title):
        return True
    return False


def _extract_youtube_id(url: str | None) -> str | None:
    if not url:
        return None
    m = _YT_URL_ID_RE.search(url)
    return m.group(1) if m and YOUTUBE_ID_RE.fullmatch(m.group(1)) else None


def _parse_duration(raw: str) -> int | None:
    if not _DURATION_RE.match(raw):
        return None
    total = 0
    for part in raw.split(":"):
        total = total * 60 + int(part)
    return total


def _parse_views(raw: str) -> int:
    m = _VIEWS_NUM_RE.search(raw.replace("\u00a0", " "))
    if not m:
        return 0
    num_text = m.group(1).replace(",", ".") if m.group(2) else m.group(1).replace(",", "").replace(".", "")
    try:
        val = float(num_text)
    except ValueError:
        return 0
    suffix = m.group(2).casefold()
    mult = {"k": 1_000, "к": 1_000, "m": 1_000_000, "м": 1_000_000, "b": 1_000_000_000}.get(suffix, 1)
    return int(val * mult)


def _strip_mv_noise(title: str) -> str:
    cleaned = _MV_TAIL_RE.sub("", title)
    cleaned = _MV_TAG_RE.sub(" ", cleaned)
    return " ".join(cleaned.split()).strip() or title.strip()


def _best_sim(a: str, b: str, *, artist: bool = False) -> float:
    na = normalize_artist(a) if artist else normalize_title(a)
    nb = normalize_artist(b) if artist else normalize_title(b)
    scores = [0.0]
    if na.text and nb.text:
        scores.append(float(fuzz.ratio(na.text, nb.text)))
        scores.append(float(fuzz.token_set_ratio(na.text, nb.text)))
    if na.latin and nb.latin:
        scores.append(float(fuzz.ratio(na.latin, nb.latin)))
        scores.append(float(fuzz.token_set_ratio(na.latin, nb.latin)))
    return max(scores)


def _match_scores(cand_title: str, cand_channel: str, primary_artist: str, eff_title: str, base_title: str) -> tuple[float, float]:
    clean_title = _strip_mv_noise(cand_title)
    clean_channel = _CHANNEL_NOISE_RE.sub("", cand_channel).strip()
    parts = _TITLE_SPLIT_RE.split(clean_title, maxsplit=1)
    if len(parts) == 2:
        left, right = parts[0].strip(), parts[1].strip()
        artist_score = max(_best_sim(clean_channel, primary_artist, artist=True), _best_sim(left, primary_artist, artist=True))
        title_score = max(
            _best_sim(right, eff_title), _best_sim(right, base_title),
            _best_sim(clean_title, eff_title), _best_sim(clean_title, base_title),
        )
        return artist_score, title_score
    artist_score = _best_sim(clean_channel, primary_artist, artist=True)
    title_score = max(_best_sim(clean_title, eff_title), _best_sim(clean_title, base_title))
    # Official label channels often format the title as "Artist Title" without a dash separator.
    norm_artist = normalize_artist(primary_artist)
    norm_cand = normalize_title(clean_title)
    if artist_score < 78.0 and (
        (norm_artist.text and norm_artist.text in norm_cand.text.split())
        or (norm_artist.latin and norm_artist.latin in norm_cand.latin.split())
    ):
        artist_score = max(artist_score, 80.0)
    return artist_score, title_score


def _duration_ok(cand_s: int | None, eff_s: int | None, *, itunes_s: int | None = None) -> bool:
    if cand_s is not None and cand_s > 0:
        if cand_s < 45:
            return False
        if itunes_s is not None and itunes_s > 0 and abs(cand_s - itunes_s) <= 25:
            return True
        if eff_s is not None and eff_s > 0:
            return max(45, eff_s - 20) <= cand_s <= eff_s + 300
    return itunes_s is None and (eff_s is None or eff_s <= 0)


def _extract_video_type(item: dict[str, object], first_col_runs: list[object]) -> str:
    def from_endpoint(ep: dict[str, object]) -> str:
        watch = _as_dict(ep.get("watchEndpoint"))
        sup = _as_dict(watch.get("watchEndpointMusicSupportedConfigs"))
        cfg = _as_dict(sup.get("watchEndpointMusicConfig"))
        return _as_str(cfg.get("musicVideoType"))

    overlay = _as_dict(item.get("overlay"))
    thumb_ov = _as_dict(overlay.get("musicItemThumbnailOverlayRenderer"))
    content = _as_dict(thumb_ov.get("content"))
    btn = _as_dict(content.get("musicPlayButtonRenderer"))
    if vtype := from_endpoint(_as_dict(btn.get("playNavigationEndpoint"))):
        return vtype
    for run in first_col_runs:
        if vtype := from_endpoint(_as_dict(_as_dict(run).get("navigationEndpoint"))):
            return vtype
    return from_endpoint(_as_dict(item.get("navigationEndpoint")))


def _parse_ytm_video_item(raw_item: dict[str, object]) -> _YtmVideo | None:
    cols: list[list[object]] = []
    for raw_col in _as_list(raw_item.get("flexColumns")):
        renderer = _as_dict(_as_dict(raw_col).get("musicResponsiveListItemFlexColumnRenderer"))
        runs = _as_list(_as_dict(renderer.get("text")).get("runs"))
        cols.append(runs)
    if len(cols) < 2:
        return None
    title = "".join(_as_str(_as_dict(r).get("text")) for r in cols[0]).strip()
    if not title:
        return None

    vid = _as_str(_as_dict(raw_item.get("playlistItemData")).get("videoId"))
    if not vid:
        ov_btn = _as_dict(_as_dict(_as_dict(raw_item.get("overlay")).get("musicItemThumbnailOverlayRenderer")).get("content")).get("musicPlayButtonRenderer")
        vid = _as_str(_as_dict(_as_dict(_as_dict(ov_btn).get("playNavigationEndpoint")).get("watchEndpoint")).get("videoId"))
    if not vid:
        for run in cols[0]:
            vid = _as_str(_as_dict(_as_dict(_as_dict(run).get("navigationEndpoint")).get("watchEndpoint")).get("videoId"))
            if vid:
                break
    if not YOUTUBE_ID_RE.fullmatch(vid):
        return None

    segments: list[list[object]] = [[]]
    for run in cols[1]:
        if _as_str(_as_dict(run).get("text")).strip() == "•":
            segments.append([])
        else:
            segments[-1].append(run)

    def seg_text(seg: list[object]) -> str:
        return "".join(_as_str(_as_dict(r).get("text")) for r in seg).strip()

    def page_type(run: object) -> str:
        browse = _as_dict(_as_dict(_as_dict(run).get("navigationEndpoint")).get("browseEndpoint"))
        sup = _as_dict(browse.get("browseEndpointContextSupportedConfigs"))
        return _as_str(_as_dict(sup.get("browseEndpointContextMusicConfig")).get("pageType"))

    duration_s: int | None = None
    views = 0
    if len(segments) > 1 and (parsed_dur := _parse_duration(seg_text(segments[-1]))) is not None:
        duration_s = parsed_dur
        segments = segments[:-1]
    if len(segments) > 1 and _VIEWS_MARK_RE.search(seg_text(segments[-1])):
        views = _parse_views(seg_text(segments[-1]))
        segments = segments[:-1]
    if len(segments) > 1 and seg_text(segments[0]) in _ROW_TYPES:
        segments = segments[1:]

    artists = [
        _as_str(_as_dict(r).get("text")).strip()
        for seg in segments
        for r in seg
        if page_type(r) in ("MUSIC_PAGE_TYPE_ARTIST", "MUSIC_PAGE_TYPE_USER_CHANNEL")
    ]
    channel = ", ".join(a for a in artists if a) or (seg_text(segments[0]) if segments else "")
    video_type = _extract_video_type(raw_item, cols[0])

    thumb_obj = _as_dict(_as_dict(raw_item.get("thumbnail")).get("musicThumbnailRenderer"))
    thumbs = _as_list(_as_dict(thumb_obj.get("thumbnail")).get("thumbnails"))
    thumb_url = _as_str(_as_dict(thumbs[-1]).get("url")) if thumbs else ""
    return _YtmVideo(
        video_id=vid, title=title, channel=channel, duration_s=duration_s,
        views=views, video_type=video_type, thumbnail_url=thumb_url or None,
    )


def _build_info(
    vid: str,
    title: str | None,
    channel: str | None,
    duration_s: int | None,
    source: str | None,
) -> MusicVideoInfo:
    return MusicVideoInfo(
        found=True, youtube_id=vid, youtube_url=WATCH_URL.format(id=vid),
        title=title, channel=channel, duration_s=duration_s,
        thumbnail_url=f"/api/video/thumb/{vid}", stream_url=f"/api/video/stream/{vid}",
        ready=is_clip_ready(vid), source=source,
    )


def _info_from_row(row: MusicVideoCache) -> MusicVideoInfo:
    if row.status != "found" or not row.youtube_id or not YOUTUBE_ID_RE.fullmatch(row.youtube_id):
        return MusicVideoInfo(found=False)
    return _build_info(row.youtube_id, row.title, row.channel, row.duration_s, row.source)


def _info_from_found(clip: _FoundClip) -> MusicVideoInfo:
    return _build_info(clip.youtube_id, clip.title, clip.channel, clip.duration_s, clip.source)


def _make_lookup_key(primary_artist: str, eff_title: str) -> str:
    na = normalize_artist(primary_artist).text or primary_artist.casefold().strip()
    nt = normalize_title(eff_title).text or eff_title.casefold().strip()
    return f"clip:{na}|{nt}"[:256]


def _facts_youtube_url(row: SongFactsCache | None) -> str | None:
    if row is None or row.status != "found":
        return None
    raw = row.payload_json.get("youtube_url")
    return raw if isinstance(raw, str) and raw else None


async def _load_context(
    s: AsyncSession, *, track_id: int | None, nd_song_id: str | None, ref: str | None,
    artist: str | None, title: str | None, duration_s: int | None, force: bool,
) -> _ResolvedQuery | None:
    track: Track | None = None
    if track_id is not None:
        track = await s.get(Track, track_id)
    elif nd_song_id or ref:
        track = await track_of(s, nd_song_id=nd_song_id, ref=ref)

    eff_artist = (track.artist if track and track.artist else artist or "").strip()
    eff_title = (track.title if track and track.title else title or "").strip()
    eff_duration_s = track.duration_s if track and track.duration_s else duration_s
    if not eff_artist or not eff_title:
        return None

    primary_artist = eff_artist.split(",")[0].strip() or eff_artist
    base_title = " ".join(_PARENS_RE.sub(" ", eff_title).split()).strip() or eff_title
    lookup_key = _make_lookup_key(primary_artist, eff_title)
    resolved_tid = track.id if track is not None else None

    cached_info: MusicVideoInfo | None = None
    if not force:
        cached_row = await s.get(MusicVideoCache, lookup_key)
        if cached_row is not None:
            ttl = FOUND_TTL if cached_row.status == "found" else NONE_TTL
            if utcnow() - cached_row.fetched_at < ttl:
                cached_info = _info_from_row(cached_row)

    facts_row: SongFactsCache | None = None
    if cached_info is None and resolved_tid is not None:
        facts_row = await s.scalar(
            select(SongFactsCache).where(SongFactsCache.track_id == resolved_tid, SongFactsCache.status == "found")
            .order_by(SongFactsCache.fetched_at.desc()).limit(1)
        )
    if cached_info is None and facts_row is None:
        if facts_key := song_facts.make_lookup_key(primary_artist, eff_title):
            facts_row = await s.get(SongFactsCache, facts_key)

    return _ResolvedQuery(
        lookup_key=lookup_key, track_id=resolved_tid, primary_artist=primary_artist,
        eff_title=eff_title, base_title=base_title, eff_duration_s=eff_duration_s,
        cached=cached_info, facts_youtube_url=_facts_youtube_url(facts_row),
    )


async def _search_ytm_videos(client: httpx.AsyncClient, query: str) -> list[_YtmVideo]:
    version = ytm_client_version()
    payload = {"context": {"client": {"clientName": "WEB_REMIX", "clientVersion": version, "hl": "en"}}, "query": query, "params": YTM_VIDEOS_PARAMS}
    headers = {"Origin": "https://music.youtube.com", "X-YouTube-Client-Name": "67", "X-YouTube-Client-Version": version}
    try:
        resp = await client.post(YTM_API_URL, json=payload, headers=headers)
        resp.raise_for_status()
        data = _as_dict(resp.json())
    except (*EXTERNAL_ERRORS, ValueError) as exc:
        log.info("YTM videos search failed for %r: %r", query, exc)
        return []
    out: list[_YtmVideo] = []
    for raw in ytm_items(data.get("contents")):
        if isinstance(raw, dict) and (parsed := _parse_ytm_video_item(raw)) is not None:
            out.append(parsed)
    return out


def _omv_candidates(videos: list[_YtmVideo], ctx: _ResolvedQuery) -> list[_FoundClip]:
    scored: list[tuple[float, int, _YtmVideo]] = []
    for cand in videos:
        if cand.video_type != "MUSIC_VIDEO_TYPE_OMV" or is_non_clip_title(cand.title, ctx.eff_title):
            continue
        if not _duration_ok(cand.duration_s, ctx.eff_duration_s):
            continue
        a_score, t_score = _match_scores(cand.title, cand.channel, ctx.primary_artist, ctx.eff_title, ctx.base_title)
        if a_score >= 78.0 and t_score >= 78.0:
            scored.append((a_score + t_score, cand.views, cand))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [
        _FoundClip(
            youtube_id=c.video_id, title=c.title, channel=c.channel or None,
            duration_s=c.duration_s, thumbnail_url=c.thumbnail_url, source="ytm_omv",
        )
        for _, _, c in scored
    ]


async def _itunes_corroborate(client: httpx.AsyncClient, ctx: _ResolvedQuery) -> int | None:
    params: dict[str, str | int] = {"term": f"{ctx.primary_artist} {ctx.base_title}", "entity": "musicVideo", "limit": 6}
    try:
        resp = await client.get(ITUNES_SEARCH_URL, params=params)
        resp.raise_for_status()
        data = _as_dict(resp.json())
    except (*EXTERNAL_ERRORS, ValueError) as exc:
        log.info("iTunes musicVideo check failed for %r: %r", ctx.lookup_key, exc)
        return None
    for raw in _as_list(data.get("results")):
        item = _as_dict(raw)
        if _as_str(item.get("wrapperType")) and _as_str(item.get("wrapperType")) != "track":
            continue
        track_name = _as_str(item.get("trackName")).strip()
        artist_name = _as_str(item.get("artistName")).strip()
        if not track_name or not artist_name or is_non_clip_title(track_name, ctx.eff_title):
            continue
        a_score = _best_sim(artist_name, ctx.primary_artist, artist=True)
        t_score = max(_best_sim(track_name, ctx.eff_title), _best_sim(track_name, ctx.base_title))
        if a_score >= 78.0 and t_score >= 78.0:
            ms = item.get("trackTimeMillis")
            return round(ms / 1000) if isinstance(ms, (int, float)) and ms > 0 else 0
    return None


async def _genius_youtube_id(ctx: _ResolvedQuery) -> str | None:
    try:
        async with make_client(headers=song_facts.BROWSER_HEADERS, timeout=10, http2=False) as client:
            await song_facts._GENIUS_LIMITER.wait()
            r = await client.get(GENIUS_SEARCH_URL, params={"per_page": 5, "q": f"{ctx.primary_artist} {ctx.base_title}"})
            r.raise_for_status()
            resp_obj = _as_dict(_as_dict(r.json()).get("response"))
            raw_hits = list(_as_list(resp_obj.get("hits")))
            for sec in _as_list(resp_obj.get("sections")):
                raw_hits.extend(_as_list(_as_dict(sec).get("hits")))
            song_id: int | None = None
            for raw_hit in raw_hits:
                res = _as_dict(_as_dict(raw_hit).get("result"))
                raw_id = res.get("id")
                if not isinstance(raw_id, int) or raw_id <= 0:
                    continue
                if song_facts._matches_genius_hit(ctx.primary_artist, ctx.eff_title, res) or (
                    ctx.base_title != ctx.eff_title
                    and song_facts._matches_genius_hit(ctx.primary_artist, ctx.base_title, res)
                ):
                    song_id = raw_id
                    break
            if song_id is None:
                return None
            await song_facts._GENIUS_LIMITER.wait()
            detail = await client.get(GENIUS_SONG_URL.format(song_id=song_id))
            detail.raise_for_status()
            song = _as_dict(_as_dict(detail.json()).get("response")).get("song")
            song_map = _as_dict(song)
            if url := song_facts.sanitize_http_url(song_map.get("youtube_url")):
                if vid := _extract_youtube_id(url):
                    return vid
            for raw_media in _as_list(song_map.get("media")):
                media = _as_dict(raw_media)
                if _as_str(media.get("provider")).casefold() == "youtube":
                    if url := song_facts.sanitize_http_url(media.get("url")):
                        if vid := _extract_youtube_id(url):
                            return vid
    except (*EXTERNAL_ERRORS, ValueError) as exc:
        log.info("Genius video lookup failed for %r: %r", ctx.lookup_key, exc)
    return None


def _corroborated_ytm_candidates(videos: list[_YtmVideo], ctx: _ResolvedQuery, itunes_dur: int) -> list[_FoundClip]:
    scored: list[tuple[bool, float, int, _YtmVideo]] = []
    for cand in videos:
        if cand.video_type not in ("MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_UGC", ""):
            continue
        if is_non_clip_title(cand.title, ctx.eff_title) or not _duration_ok(cand.duration_s, ctx.eff_duration_s, itunes_s=itunes_dur):
            continue
        a_score, t_score = _match_scores(cand.title, cand.channel, ctx.primary_artist, ctx.eff_title, ctx.base_title)
        if max(a_score, t_score) >= 80.0:
            scored.append((a_score >= 78.0 and t_score >= 78.0, a_score + t_score, cand.views, cand))
    scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [
        _FoundClip(
            youtube_id=c.video_id, title=c.title, channel=c.channel or None,
            duration_s=c.duration_s, thumbnail_url=c.thumbnail_url, source="itunes+ytm_ugc",
        )
        for _, _, _, c in scored
    ]


def _clip_from_id(vid: str, by_id: dict[str, _YtmVideo], ctx: _ResolvedQuery, itunes_dur: int, source: str) -> _FoundClip | None:
    matched = by_id.get(vid)
    if matched is not None and is_non_clip_title(matched.title, ctx.eff_title):
        return None
    return _FoundClip(
        youtube_id=vid, title=matched.title if matched else ctx.eff_title,
        channel=matched.channel if matched and matched.channel else ctx.primary_artist,
        duration_s=matched.duration_s if matched else (itunes_dur or ctx.eff_duration_s),
        thumbnail_url=matched.thumbnail_url if matched else None, source=source,
    )


async def _verify_oembed_clip(client: httpx.AsyncClient, clip: _FoundClip, track_title: str) -> _FoundClip | None:
    try:
        r = await client.get(YOUTUBE_OEMBED_URL, params={"url": WATCH_URL.format(id=clip.youtube_id), "format": "json"})
        data = r.json() if r.status_code == 200 else None
    except (*EXTERNAL_ERRORS, ValueError) as exc:
        log.info("youtube oembed failed for %s: %r", clip.youtube_id, exc)
        return clip
    if r.status_code in (401, 404):
        return None
    if not isinstance(data, dict):
        return clip
    real_title, author = str(data.get("title") or "").strip(), str(data.get("author_name") or "").strip()
    if real_title and is_non_clip_title(real_title, track_title):
        return None
    return _FoundClip(
        youtube_id=clip.youtube_id, title=clip.title or real_title, channel=clip.channel or author or None,
        duration_s=clip.duration_s, thumbnail_url=clip.thumbnail_url, source=clip.source,
    )


async def _pick_verified(
    client: httpx.AsyncClient, cands: list[_FoundClip], track_title: str, rejected: set[str],
) -> _FoundClip | None:
    for cand in cands:
        if cand.youtube_id in rejected:
            continue
        if (verified := await _verify_oembed_clip(client, cand, track_title)) is not None:
            return verified
        rejected.add(cand.youtube_id)
    return None


async def _run_discovery(ctx: _ResolvedQuery) -> _FoundClip | None:
    videos: list[_YtmVideo] = []
    seen_ids: set[str] = set()
    rejected_ids: set[str] = set()
    async with make_client(timeout=12) as ytm_client:
        queries = [f"{ctx.primary_artist} {ctx.eff_title}"]
        if ctx.base_title.casefold() != ctx.eff_title.casefold():
            queries.append(f"{ctx.primary_artist} {ctx.base_title}")
        for q in queries:
            for item in await _search_ytm_videos(ytm_client, q):
                if item.video_id not in seen_ids:
                    seen_ids.add(item.video_id)
                    videos.append(item)
            if (hit := await _pick_verified(ytm_client, _omv_candidates(videos, ctx), ctx.eff_title, rejected_ids)) is not None:
                return hit

    async with make_client(timeout=10) as client:
        itunes_dur = await _itunes_corroborate(client, ctx)
        if itunes_dur is None:
            return None
        by_id = {v.video_id: v for v in videos}
        if (facts_vid := _extract_youtube_id(ctx.facts_youtube_url)) and (clip := _clip_from_id(facts_vid, by_id, ctx, itunes_dur, "itunes+facts")):
            if (hit := await _pick_verified(client, [clip], ctx.eff_title, rejected_ids)) is not None:
                return hit
        if (genius_vid := await _genius_youtube_id(ctx)) and (clip := _clip_from_id(genius_vid, by_id, ctx, itunes_dur, "itunes+genius")):
            if (hit := await _pick_verified(client, [clip], ctx.eff_title, rejected_ids)) is not None:
                return hit
        return await _pick_verified(client, _corroborated_ytm_candidates(videos, ctx, itunes_dur), ctx.eff_title, rejected_ids)


async def _store_cache(ctx: _ResolvedQuery, found: _FoundClip | None) -> None:
    values: dict[str, object] = {
        "lookup_key": ctx.lookup_key, "track_id": ctx.track_id,
        "status": "found" if found is not None else "none",
        "youtube_id": found.youtube_id if found is not None else None,
        "title": found.title[:512] if found is not None else None,
        "channel": found.channel[:256] if found is not None and found.channel else None,
        "duration_s": found.duration_s if found is not None else None,
        "thumbnail_url": found.thumbnail_url[:1024] if found is not None and found.thumbnail_url else None,
        "source": found.source[:32] if found is not None else None,
        "fetched_at": utcnow(),
    }
    async with session_scope() as s:
        await s.execute(
            pg_insert(MusicVideoCache).values(**values)
            .on_conflict_do_update(index_elements=[MusicVideoCache.lookup_key], set_=values)
        )


async def discover_music_video(
    *, track_id: int | None = None, nd_song_id: str | None = None, ref: str | None = None,
    artist: str | None = None, title: str | None = None, duration_s: int | None = None,
    force: bool = False,
) -> MusicVideoInfo:
    """Resolve and cache an official YouTube music video without holding DB connections across HTTP calls."""
    async with session_scope() as s:
        ctx = await _load_context(
            s, track_id=track_id, nd_song_id=nd_song_id, ref=ref,
            artist=artist, title=title, duration_s=duration_s, force=force,
        )
        await s.commit()
    if ctx is None:
        return MusicVideoInfo(found=False)
    if ctx.cached is not None:
        return ctx.cached
    found = await _run_discovery(ctx)
    await _store_cache(ctx, found)
    return _info_from_found(found) if found is not None else MusicVideoInfo(found=False)


class _ClipYdlLogger:
    def debug(self, msg: str) -> None:
        if not msg.startswith("[debug]"):
            log.debug("%s", redact_proxy_url(msg))

    def info(self, msg: str) -> None:
        log.debug("%s", redact_proxy_url(msg))

    def warning(self, msg: str) -> None:
        log.warning("clip yt-dlp: %s", redact_proxy_url(msg))

    def error(self, msg: str) -> None:
        log.error("clip yt-dlp: %s", redact_proxy_url(msg))


def _translate_ytdlp_error(msg: str) -> ServiceError:
    text = msg.lower().replace("’", "'")
    if "cookies" in text and ("no longer valid" in text or "rotated" in text):
        return ServiceError("youtube", "auth", COOKIES_MESSAGE)
    if "confirm you're not a bot" in text:
        return ServiceError("youtube", "refused", BOT_MESSAGE)
    if "http error 429" in text or "too many requests" in text:
        return ServiceError("youtube", "limited", RATE_MESSAGE)
    if any(token in text for token in ("video unavailable", "private video", "removed", "not available")):
        return ServiceError("youtube", "not_found", "Клип недоступен или удалён на YouTube.")
    if any(token in text for token in ("sign in to confirm your age", "age-restricted")):
        return ServiceError("youtube", "auth", "YouTube ограничил доступ к этому клипу.")
    if any(token in text for token in ("timed out", "timeout", "connection", "http error 5")):
        return ServiceError("youtube", "unavailable", "Не удалось загрузить клип с YouTube — попробуйте позже.")
    return ServiceError("youtube", "refused", "Не удалось подготовить клип с YouTube — попробуйте позже.")


def _prune_clips(target_dir: Path, *, keep: Path | None = None) -> None:
    entries: list[tuple[float, int, Path]] = []
    total = 0
    for ext in ("*.mp4", "*.jpg"):
        for path in target_dir.glob(ext):
            if path.name.startswith("."):
                continue
            try:
                st = path.stat()
            except OSError as exc:
                log.debug("clips: stat skipped %s: %r", path, exc)
                continue
            total += st.st_size
            entries.append((st.st_mtime, st.st_size, path))
    if total <= MAX_CLIPS_BYTES:
        return
    entries.sort(key=lambda item: item[0])
    keep_resolved = keep.resolve() if keep is not None else None
    for _, size, path in entries:
        if total <= MAX_CLIPS_BYTES:
            break
        if keep_resolved is not None and path.resolve() == keep_resolved:
            continue
        try:
            path.unlink()
            total -= size
        except OSError as exc:
            log.warning("clips: failed to prune %s: %r", path, exc)


def _download_clip_sync(youtube_id: str) -> Path:
    vid = validate_youtube_id(youtube_id)
    target_dir = clips_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    final_path = target_dir / f"{vid}.mp4"
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp_{vid}_", dir=target_dir))
    watch_url = WATCH_URL.format(id=vid)
    pid, proxy, _ = outbound.proxy_route("youtube")
    t0 = time.monotonic()

    opts: dict[str, object] = {
        "quiet": True, "no_warnings": False, "noprogress": True, "noplaylist": True,
        "socket_timeout": 30, "retries": 2, "fragment_retries": 2, "extractor_retries": 1,
        "max_filesize": 250 * 1024 * 1024, "format": CLIP_FORMAT, "merge_output_format": "mp4",
        "postprocessor_args": {"merger": ["-movflags", "+faststart"]},
        "outtmpl": str(tmp_dir / f"{vid}.%(ext)s"), "logger": _ClipYdlLogger(),
    }
    if proxy:
        opts["proxy"] = proxy
    if po_url := os.environ.get("YTDLP_POT_BASE_URL"):
        opts["extractor_args"] = {"youtubepot-bgutilhttp": {"base_url": [po_url]}}
    if cache_dir := os.environ.get("YTDLP_CACHE_DIR"):
        opts["cachedir"] = cache_dir
    if js := detect_js_runtimes():
        opts["js_runtimes"] = js
    ffmpeg = os.environ.get("FFMPEG_BIN")
    if ffmpeg and os.path.sep in ffmpeg:
        opts["ffmpeg_location"] = ffmpeg

    cookies = MozillaCookieJar()
    if cookies_path := os.environ.get("YTDLP_COOKIES_FILE"):
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", category=UserWarning, module="http.cookiejar")
                cookies.load(cookies_path, ignore_discard=True, ignore_expires=True)
        except (OSError, LoadError, ValueError):
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise ServiceError(
                "youtube", "auth",
                "Не удалось прочитать cookies YouTube. Владельцу сервера нужно проверить файл cookies.",
            ) from None

    rec_status: int | None = None
    rec_size: int | None = None
    rec_error: str | None = None
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            for cookie in cookies:
                if cookie.domain.lstrip(".") == "youtube.com" or cookie.domain.endswith(".youtube.com"):
                    if cookie.expires == 0:
                        cookie.expires, cookie.discard = None, True
                    ydl.cookiejar.set_cookie(cookie)
            info = _as_dict(ydl.extract_info(watch_url, download=False))
            dur = info.get("duration")
            if isinstance(dur, (int, float)) and dur > 1200:
                raise ServiceError("youtube", "refused", "Клип слишком длинный для кеширования (более 20 минут).")
            if hasattr(ydl, "process_ie_result"):
                info = _as_dict(ydl.process_ie_result(info, download=True))
            else:
                info = _as_dict(ydl.extract_info(watch_url, download=True))
        produced: Path | None = None
        for raw_dl in _as_list(info.get("requested_downloads")):
            fp = _as_str(_as_dict(raw_dl).get("filepath"))
            if fp and Path(fp).is_file():
                produced = Path(fp)
                break
        if produced is None:
            candidates = sorted(tmp_dir.glob("*.mp4"), key=lambda p: p.stat().st_size, reverse=True)
            produced = candidates[0] if candidates else None
        if produced is None or produced.stat().st_size <= MIN_CLIP_BYTES:
            raise ServiceError("youtube", "bad_answer", "YouTube вернул пустой или повреждённый видеофайл.")
        rec_size = produced.stat().st_size
        os.replace(produced, final_path)
        _prune_clips(target_dir, keep=final_path)
        rec_status = 200
        return final_path
    except ServiceError as exc:
        rec_error = exc.kind
        raise
    except (DownloadError, ExtractorError) as exc:
        err = _translate_ytdlp_error(str(exc))
        rec_error = err.kind
        raise err from None
    except OSError as exc:
        rec_error = type(exc).__name__
        raise ServiceError("youtube", "unavailable", "Не удалось сохранить клип на диск сервера.") from None
    finally:
        outbound.record(
            service="youtube", method="GET", host="www.youtube.com",
            path=outbound.clean_path(watch_url), elapsed_s=time.monotonic() - t0,
            status=rec_status, size=rec_size, error=rec_error, proxy_id=pid,
        )
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def _ensure_registered_clip(vid: str) -> None:
    async with session_scope() as s:
        known = await s.scalar(
            select(MusicVideoCache.lookup_key)
            .where(MusicVideoCache.youtube_id == vid, MusicVideoCache.status == "found")
            .limit(1)
        )
    if known is None:
        raise ServiceError("youtube", "not_found", "Клип не зарегистрирован в каталоге треков.")


async def prepare_clip(youtube_id: str, *, require_cached: bool = False) -> Path:
    """Download and cache a 720p H.264/AAC MP4 clip with per-video concurrency deduplication."""
    vid = validate_youtube_id(youtube_id)
    if (existing := await asyncio.to_thread(clip_file_path, vid)) is not None:
        await asyncio.to_thread(os.utime, existing)
        return existing
    if require_cached:
        await _ensure_registered_clip(vid)
    task = _INFLIGHT_CLIPS.get(vid)
    if task is None or task.done():
        async def _run() -> Path:
            async with _CLIP_DOWNLOAD_SEM:
                if (ready := await asyncio.to_thread(clip_file_path, vid)) is not None:
                    await asyncio.to_thread(os.utime, ready)
                    return ready
                return await asyncio.to_thread(_download_clip_sync, vid)

        task = asyncio.create_task(_run())
        _INFLIGHT_CLIPS[vid] = task

        def _cleanup(done: asyncio.Task[Path]) -> None:
            if _INFLIGHT_CLIPS.get(vid) is done:
                _INFLIGHT_CLIPS.pop(vid, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(_cleanup)
    return await asyncio.shield(task)


def _write_thumb_sync(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".thumb_{path.stem}_", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, path)
    except OSError:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _read_thumb_sync(path: Path) -> bytes | None:
    try:
        if path.is_file() and path.stat().st_size > 0:
            return path.read_bytes()
    except OSError:
        return None
    return None


async def fetch_thumbnail(youtube_id: str, *, require_cached: bool = False) -> bytes:
    """Return cached JPEG thumbnail bytes for `youtube_id`, fetching through the Hub's YouTube proxy."""
    vid = validate_youtube_id(youtube_id)
    thumb_path = clips_dir() / f"{vid}.jpg"
    if cached := await asyncio.to_thread(_read_thumb_sync, thumb_path):
        return cached
    if require_cached:
        await _ensure_registered_clip(vid)
    async with make_client(timeout=10) as client:
        for template in THUMB_URLS:
            url = template.format(vid=vid)
            try:
                resp = await client.get(url)
            except EXTERNAL_ERRORS as exc:
                log.info("clip thumbnail fetch failed for %s: %r", vid, exc)
                continue
            ctype = resp.headers.get("content-type", "").lower()
            if resp.status_code == 200 and resp.content and (ctype.startswith("image/") or resp.content[:2] == b"\xff\xd8"):
                await asyncio.to_thread(_write_thumb_sync, thumb_path, resp.content)
                return resp.content
    raise ServiceError("youtube", "not_found", "Обложка клипа не найдена.")
