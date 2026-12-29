"""What yt-dlp and YouTube Music answer, made into candidates: their artist, duration, bitrate and date."""

from __future__ import annotations

import re
from datetime import date

from app.providers.base import Candidate, TrackQuery

WATCH_URL = "https://www.youtube.com/watch?v={id}"


YTM_CLIENT_VERSION = "1.20260707.12.00"  # used when yt-dlp's own (kept current by its updates) can't be read


_DURATION_RE = re.compile(r"^\d+(?::\d{2}){1,2}$")


_YTM_ROW_TYPES = {"Song", "Video"}  # a leading type label (unfiltered results)


_TOPIC_SUFFIX = re.compile(r"\s*-\s*Topic$", re.IGNORECASE)


_VEVO_SUFFIX = re.compile(r"VEVO$")


_PREFIX_RE = re.compile(r"^([a-z]+?)(\d+|all)?:$")


def clean_artist(name: str | None) -> str:
    """Strip YouTube auto-channel decorations: 'Кино - Topic' -> 'Кино'."""
    name = (name or "").strip()
    name = _TOPIC_SUFFIX.sub("", name)
    return name.strip()


def _parse_upload_date(v: object) -> date | None:
    if not v:
        return None
    s = str(v)
    try:
        return date(int(s[0:4]), int(s[4:6]), int(s[6:8])) if len(s) == 8 and s.isdigit() else date.fromisoformat(s)
    except ValueError:
        return None


def _best_abr(info: dict) -> int | None:
    if info.get("abr"):
        return round(float(info["abr"]))
    for rf in info.get("requested_formats") or []:
        if rf.get("acodec") not in (None, "none") and rf.get("abr"):
            return round(float(rf["abr"]))
    abrs = [
        float(f["abr"]) for f in info.get("formats") or []
        if f.get("abr") and f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")
    ]
    return round(max(abrs)) if abrs else None


def entry_to_candidate(entry: dict, source: str = "ytsearch") -> Candidate | None:
    """Map a yt-dlp info dict (flat search entry or full extraction) to a Candidate. None if unusable."""
    vid = entry.get("id")
    if not vid or (entry.get("_type") == "url" and entry.get("ie_key") not in (None, "Youtube")):
        return None
    if entry.get("live_status") in {"is_live", "is_upcoming"}:
        return None

    raw_title = (entry.get("title") or "").strip()
    track = (entry.get("track") or "").strip()
    artists = [a for a in (entry.get("artists") or []) if a]
    artist = ", ".join(artists) if artists else (entry.get("artist") or entry.get("creator") or "").strip()
    channel = entry.get("channel") or entry.get("uploader") or ""
    title = track or raw_title
    if not artist:
        if _TOPIC_SUFFIX.search(channel):
            artist = clean_artist(channel)  # auto-generated "Artist - Topic" upload: title is the bare track title
        elif not track and " - " in raw_title:
            # regular upload "Artist - Title": trust the title over a random channel name
            artist, title = (p.strip() for p in raw_title.split(" - ", 1))
        else:
            artist = _VEVO_SUFFIX.sub("", clean_artist(channel)).strip()
    if not title:
        return None

    duration = entry.get("duration")
    thumbs = entry.get("thumbnails") or []
    cover = entry.get("thumbnail") or (thumbs[-1].get("url") if thumbs else None)
    year = entry.get("release_year")
    extra = {
        "source": source,
        "channel": channel or None,
        "channel_id": entry.get("channel_id"),
        "original_title": raw_title or None,
        "view_count": entry.get("view_count"),
        "channel_is_verified": entry.get("channel_is_verified"),
        "acodec": entry.get("acodec") if entry.get("acodec") not in (None, "none") else None,
        "release_date": entry.get("release_date"),
    }
    if code := entry.get("isrc"):
        extra["isrc"] = code
    return Candidate(
        provider="ytdlp",
        provider_id=str(vid),
        artist=artist,
        title=title,
        duration_s=round(float(duration)) if duration else None,
        bitrate_kbps=_best_abr(entry),
        explicit=None,  # YouTube doesn't expose the explicit flag
        upload_date=_parse_upload_date(entry.get("upload_date")),
        page_url=WATCH_URL.format(id=vid),
        download_url=None,
        cover_url=cover,
        album=entry.get("album") or None,
        year=int(year) if year else None,
        extra={k: v for k, v in extra.items() if v is not None},
    )


def listen_format(info: dict) -> dict | None:
    """The format `LISTEN_FORMAT` would pick among an extraction's formats: audio-only m4a with the best bitrate,
    else any audio-only format (plain HTTP(S), not HLS/DASH manifests)."""
    audio = [
        f for f in info.get("formats") or []
        if f.get("url") and f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")
        and f.get("protocol", "https") in ("http", "https")
    ]
    m4a = [f for f in audio if f.get("ext") == "m4a"]
    pool = m4a or audio
    return max(pool, key=lambda f: f.get("abr") or f.get("tbr") or 0) if pool else None


def ytm_client_version() -> str:
    try:
        from yt_dlp.extractor.youtube._base import INNERTUBE_CLIENTS

        return str(INNERTUBE_CLIENTS["web_music"]["INNERTUBE_CONTEXT"]["client"]["clientVersion"])
    except (ImportError, KeyError, TypeError, AttributeError):
        return YTM_CLIENT_VERSION


def ytm_items(o: object) -> list[dict]:
    """The song rows (`musicResponsiveListItemRenderer`) of a YouTube Music search response, in order."""
    out: list[dict] = []
    stack = [o]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if isinstance(item := cur.get("musicResponsiveListItemRenderer"), dict):
                out.append(item)
                continue
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))
    return out


def _parse_duration(s: str) -> int | None:
    if not _DURATION_RE.match(s):
        return None
    total = 0
    for part in s.split(":"):
        total = total * 60 + int(part)
    return total


def ytm_item_to_candidate(item: dict) -> Candidate | None:
    """Map a YouTube Music search row to a Candidate: title in the first column, "artists • album • duration"
    in the second, an Explicit badge. None if it isn't a playable song."""
    vid = (item.get("playlistItemData") or {}).get("videoId")
    cols = [
        ((c.get("musicResponsiveListItemFlexColumnRenderer") or {}).get("text") or {}).get("runs") or []
        for c in item.get("flexColumns") or []
    ]
    if not vid or len(cols) < 2:
        return None
    title = "".join(r.get("text", "") for r in cols[0]).strip()
    segments: list[list[dict]] = [[]]
    for r in cols[1]:
        if r.get("text", "").strip() == "•":
            segments.append([])
        else:
            segments[-1].append(r)

    def page_type(r: dict) -> str:
        cfg = ((r.get("navigationEndpoint") or {}).get("browseEndpoint") or {}).get(
            "browseEndpointContextSupportedConfigs") or {}
        return (cfg.get("browseEndpointContextMusicConfig") or {}).get("pageType", "")

    def _seg_text(seg: list[dict]) -> str:
        return "".join(r.get("text", "") for r in seg).strip()

    duration = _parse_duration(_seg_text(segments[-1])) if len(segments) > 1 else None
    if duration is not None:
        segments = segments[:-1]
    if len(segments) > 1 and _seg_text(segments[0]) in _YTM_ROW_TYPES:
        segments = segments[1:]
    # the runs link to artist and album pages, or (another variant of the response) are plain text in that order
    artists = [_seg_text([r]) for seg in segments for r in seg if page_type(r) == "MUSIC_PAGE_TYPE_ARTIST"]
    albums = [_seg_text([r]) for seg in segments for r in seg if page_type(r) == "MUSIC_PAGE_TYPE_ALBUM"]
    if artists or albums:
        artist = ", ".join(artists) or _seg_text(segments[0])
        album = albums[0] if albums else None
    else:
        artist = _seg_text(segments[0])
        album = _seg_text(segments[1]) if len(segments) > 1 else None
    if not title or not artist:
        return None
    badges = [((b.get("musicInlineBadgeRenderer") or {}).get("icon") or {}).get("iconType")
              for b in item.get("badges") or []]
    thumbs = (((item.get("thumbnail") or {}).get("musicThumbnailRenderer") or {}).get("thumbnail") or {}).get(
        "thumbnails") or []
    return Candidate(
        provider="ytdlp",
        provider_id=str(vid),
        artist=artist,
        title=title,
        duration_s=duration,
        explicit=True if "MUSIC_EXPLICIT_BADGE" in badges else None,  # no badge doesn't mean a clean version
        page_url=WATCH_URL.format(id=vid),
        cover_url=thumbs[-1].get("url") if thumbs else None,
        album=album,
        extra={"source": "ytmusic"},
    )


def search_text(q: TrackQuery) -> str:
    parts = [q.artist, "-", q.title] if q.artist and q.title else [q.artist or q.title]
    if q.version:
        parts.append(q.version)
    return " ".join(p for p in parts if p).strip()


def ytsearch_query(prefix: str, text: str, limit: int) -> str:
    """`'ytsearch5:'` + limit 10 -> `'ytsearch10:<text>'` (keeps the configured search key)."""
    m = _PREFIX_RE.match(prefix.strip())
    key = m.group(1) if m else "ytsearch"
    return f"{key}{max(1, limit)}:{text}"
