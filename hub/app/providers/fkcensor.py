"""FkCensorData integration (`fcensor-data/FkCensorData` list_v2.json):
- 3 300+ uncensored original audio replacements indexed by Yandex Music track ID;
- 1 400+ uncensored synced `.lrc` lyrics indexed by Yandex Music track ID.

The external ~740 KB manifest is cached on disk (`DATA_DIR/fkcensor/list_v2.json`) with ETag revalidation
every 12 hours and loaded into lightweight in-memory dicts (O(1) lookup, zero PostgreSQL bloat).
Only actually downloaded files/lyrics enter the library's normal `TrackFile` / `Lyrics` / `CandidateCheck` tables.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import get_settings
from app.errors import EXTERNAL_ERRORS
from app.matching.normalize import normalize_artist, normalize_title
from app.net import make_client
from app.providers.base import Candidate, ProgressCb, ProviderError, StreamSource, TrackQuery

log = logging.getLogger(__name__)

DEFAULT_LIST_URL = "https://raw.githubusercontent.com/fcensor-data/FkCensorData/refs/heads/main/list_v2.json"
REFRESH_TTL_S = 12 * 3600
ERROR_BACKOFF_S = 15 * 60
UA = "HomeMusic/0.1 (FkCensorData client)"


@dataclass(frozen=True, slots=True)
class FkAudioEntry:
    ym_id: str
    url: str
    duration_ms: int | None = None


@dataclass(frozen=True, slots=True)
class FkParsedIndex:
    audio: dict[str, FkAudioEntry]
    lyrics: dict[str, str]
    audio_by_name: dict[tuple[str, str], FkAudioEntry]
    lyrics_by_name: dict[tuple[str, str], str]


def _httpsify(raw: str) -> str:
    s = raw.strip()
    if not s:
        return ""
    if "://" in s:
        return s
    return f"https://{s.lstrip('/')}"


def _with_version(url: str, v: Any) -> str:
    if v is None or v == "":
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}v={v}"


def _from_template(template: str | None, raw: Any) -> str | None:
    if isinstance(raw, int):
        return template.replace("%%", str(raw)) if template else None
    if isinstance(raw, str):
        if "://" in raw or raw.startswith("raw.githubusercontent.com/"):
            return raw
        return template.replace("%%", raw) if template else None
    return None


def _name_key(artist: str | None, title: str | None) -> tuple[str, str] | None:
    if not artist or not title:
        return None
    na = normalize_artist(artist)
    nt = normalize_title(title).text
    return (na, nt) if na and nt else None


def _extract_artist_names(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name:
                out.append(name)
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def parse_list_v2(data: Any) -> FkParsedIndex:
    """Parse `list_v2.json` into O(1) lookup maps for uncensored audio & LRC lyrics by Yandex ID and (artist, title)."""
    audio: dict[str, FkAudioEntry] = {}
    lyrics: dict[str, str] = {}
    audio_by_name: dict[tuple[str, str], FkAudioEntry] = {}
    lyrics_by_name: dict[tuple[str, str], str] = {}

    if not isinstance(data, dict):
        return FkParsedIndex(audio=audio, lyrics=lyrics, audio_by_name=audio_by_name, lyrics_by_name=lyrics_by_name)

    sources = data.get("sources")
    if not isinstance(sources, list):
        sources = [data]

    storages: list[dict[str, Any]] = []
    track_meta_names: dict[str, tuple[list[str], str]] = {}
    album_track_artists: dict[str, list[str]] = {}

    for src in sources:
        if not isinstance(src, dict):
            continue
        raw_storages = src.get("tracksStorages")
        if isinstance(raw_storages, list):
            # Newer sources prepend storages (matches inject.js precedence)
            storages = [s for s in raw_storages if isinstance(s, dict)] + storages
        raw_albums = src.get("albums")
        if isinstance(raw_albums, dict):
            for alb in raw_albums.values():
                if not isinstance(alb, dict):
                    continue
                alb_arts = _extract_artist_names(alb.get("artists"))
                for vol in alb.get("volumes") or []:
                    if not isinstance(vol, list):
                        continue
                    for item in vol:
                        if not isinstance(item, dict) or item.get("id") is None:
                            continue
                        tid = str(item["id"])
                        t_arts = _extract_artist_names(item.get("artists")) or alb_arts
                        if t_arts and tid not in album_track_artists:
                            album_track_artists[tid] = t_arts
                        if isinstance(item.get("title"), str) and item["title"].strip() and tid not in track_meta_names:
                            track_meta_names[tid] = (t_arts, item["title"].strip())
        raw_tracks = src.get("tracks")
        if isinstance(raw_tracks, dict):
            for tid_raw, meta in raw_tracks.items():
                if not isinstance(meta, dict):
                    continue
                tid = str(tid_raw)
                fk = meta.get("__fckCensor")
                if isinstance(fk, dict):
                    lrc_raw = fk.get("lyrics")
                    if isinstance(lrc_raw, str) and lrc_raw.strip() and tid not in lyrics:
                        lyrics[tid] = _httpsify(lrc_raw)
                title = meta.get("title")
                if isinstance(title, str) and title.strip():
                    t_arts = _extract_artist_names(meta.get("artists")) or album_track_artists.get(tid, [])
                    if tid not in track_meta_names or (t_arts and not track_meta_names[tid][0]):
                        track_meta_names[tid] = (t_arts, title.strip())

    for storage in storages:
        template = storage.get("urlTemplate")
        if not isinstance(template, str) or not template.strip():
            template = None

        raw_map = storage.get("tracks")
        if isinstance(raw_map, dict):
            for tid_raw, val in raw_map.items():
                tid = str(tid_raw)
                if tid in audio:
                    continue
                if isinstance(val, dict):
                    raw_url = _from_template(template, val.get("url") if val.get("url") is not None else tid)
                    dur = val.get("durationMs") if isinstance(val.get("durationMs"), (int, float)) else None
                    ver = val.get("v")
                else:
                    raw_url = _from_template(template, val)
                    dur = None
                    ver = None
                if raw_url:
                    url = _httpsify(_with_version(raw_url, ver))
                    if url:
                        audio[tid] = FkAudioEntry(ym_id=tid, url=url, duration_ms=int(dur) if dur else None)

        if not template:
            continue
        raw_ids = storage.get("trackIds")
        if isinstance(raw_ids, list):
            for item in raw_ids:
                if isinstance(item, dict):
                    tid_val = item.get("id")
                    if tid_val is None:
                        continue
                    tid = str(tid_val)
                    dur = item.get("durationMs") if isinstance(item.get("durationMs"), (int, float)) else None
                    ver = item.get("v")
                elif isinstance(item, (int, str)):
                    tid = str(item)
                    dur = None
                    ver = None
                else:
                    continue
                if tid in audio:
                    continue
                url = _httpsify(_with_version(template.replace("%%", tid), ver))
                if url:
                    audio[tid] = FkAudioEntry(ym_id=tid, url=url, duration_ms=int(dur) if dur else None)

    # Secondary O(1) lookup by (normalized_artist, normalized_title) for removed tracks opened via MB/Spotify/Apple
    for tid, (arts, title) in track_meta_names.items():
        if not arts:
            arts = album_track_artists.get(tid, [])
        if not arts:
            continue
        entry = audio.get(tid)
        lrc = lyrics.get(tid)
        if entry is None and lrc is None:
            continue
        for art in arts:
            k = _name_key(art, title)
            if k is None:
                continue
            if entry is not None and k not in audio_by_name:
                audio_by_name[k] = entry
            if lrc is not None and k not in lyrics_by_name:
                lyrics_by_name[k] = lrc

    return FkParsedIndex(
        audio=audio,
        lyrics=lyrics,
        audio_by_name=audio_by_name,
        lyrics_by_name=lyrics_by_name,
    )


def _sniff_audio_ext(head: bytes, content_type: str | None, url: str) -> str:
    if head.startswith(b"fLaC"):
        return ".flac"
    if head.startswith(b"OggS"):
        return ".ogg"
    if head.startswith(b"RIFF") and b"WAVE" in head[:16]:
        return ".wav"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return ".m4a"
    if head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return ".mp3"
    ct = (content_type or "").lower()
    if "flac" in ct:
        return ".flac"
    if "mp4" in ct or "aac" in ct or "m4a" in ct:
        return ".m4a"
    if "ogg" in ct or "opus" in ct:
        return ".ogg"
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix in (".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav"):
        return suffix
    return ".mp3"


class FkCensorIndex:
    """On-disk + in-memory cache of FkCensorData's `list_v2.json`."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._parsed: FkParsedIndex | None = None
        self._fetched_at: float = 0.0
        self._failed_at: float = 0.0
        self._etag: str | None = None

    def _cache_dir(self) -> Path:
        return get_settings().data_dir / "fkcensor"

    def _list_path(self) -> Path:
        return self._cache_dir() / "list_v2.json"

    def _meta_path(self) -> Path:
        return self._cache_dir() / "meta.json"

    def _load_disk_sync(self) -> bool:
        path = self._list_path()
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self._parsed = parse_list_v2(data)
            if self._meta_path().is_file():
                meta = json.loads(self._meta_path().read_text(encoding="utf-8"))
                self._etag = meta.get("etag")
                self._fetched_at = float(meta.get("fetched_at") or path.stat().st_mtime)
            else:
                self._fetched_at = path.stat().st_mtime
            return True
        except (OSError, ValueError) as exc:
            log.warning("fkcensor: failed to read disk cache: %r", exc)
            return False

    def _save_disk_sync(self, raw: bytes, etag: str | None, fetched_at: float) -> None:
        d = self._cache_dir()
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "list_v2.json.tmp"
        tmp.write_bytes(raw)
        tmp.replace(self._list_path())
        self._meta_path().write_text(
            json.dumps({"etag": etag, "fetched_at": fetched_at}),
            encoding="utf-8",
        )

    def _enabled(self) -> bool:
        return bool(get_settings().cfg.sources.fkcensor_enabled)

    def _url(self) -> str:
        return (get_settings().cfg.sources.fkcensor_url or DEFAULT_LIST_URL).strip()

    async def ensure(self, *, force: bool = False) -> FkParsedIndex:
        empty = FkParsedIndex(audio={}, lyrics={}, audio_by_name={}, lyrics_by_name={})
        if not self._enabled():
            return empty
        now = time.time()
        if not force and self._parsed is not None and (now - self._fetched_at) < REFRESH_TTL_S:
            return self._parsed
        async with self._lock:
            now = time.time()
            if self._parsed is None:
                await asyncio.to_thread(self._load_disk_sync)
            if not force and self._parsed is not None and (now - self._fetched_at) < REFRESH_TTL_S:
                return self._parsed
            if not force and self._failed_at and (now - self._failed_at) < ERROR_BACKOFF_S:
                return self._parsed or empty

            headers = {"User-Agent": UA}
            if self._etag and self._parsed is not None:
                headers["If-None-Match"] = self._etag
            try:
                async with make_client(headers=headers, timeout=25) as client:
                    resp = await client.get(self._url())
                if resp.status_code == 304 and self._parsed is not None:
                    self._fetched_at = now
                    await asyncio.to_thread(
                        self._meta_path().write_text,
                        json.dumps({"etag": self._etag, "fetched_at": now}),
                        "utf-8",
                    )
                    return self._parsed
                resp.raise_for_status()
                raw = resp.content
                parsed = parse_list_v2(json.loads(raw.decode("utf-8")))
                etag = resp.headers.get("etag")
                await asyncio.to_thread(self._save_disk_sync, raw, etag, now)
                self._parsed = parsed
                self._etag = etag
                self._fetched_at = now
                self._failed_at = 0.0
                log.info(
                    "fkcensor: refreshed index (%d audio, %d by_name, %d lyrics)",
                    len(parsed.audio),
                    len(parsed.audio_by_name),
                    len(parsed.lyrics),
                )
                return parsed
            except (*EXTERNAL_ERRORS, ValueError, OSError) as exc:
                self._failed_at = now
                log.warning("fkcensor: index refresh failed (using cached=%s): %r", self._parsed is not None, exc)
                return self._parsed or empty

    async def get_audio(
        self,
        ym_id: str | None,
        *,
        artist: str | None = None,
        title: str | None = None,
        duration_s: int | None = None,
    ) -> FkAudioEntry | None:
        idx = await self.ensure()
        if ym_id:
            if found := idx.audio.get(str(ym_id).strip()):
                return found
        if k := _name_key(artist, title):
            if found := idx.audio_by_name.get(k):
                if duration_s and found.duration_ms and abs(round(found.duration_ms / 1000) - duration_s) > 12:
                    return None
                return found
        return None

    async def get_lyrics_url(
        self,
        ym_id: str | None,
        *,
        artist: str | None = None,
        title: str | None = None,
    ) -> str | None:
        idx = await self.ensure()
        if ym_id:
            if found := idx.lyrics.get(str(ym_id).strip()):
                return found
        if k := _name_key(artist, title):
            return idx.lyrics_by_name.get(k)
        return None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled(),
            "cached": self._parsed is not None,
            "audio_count": len(self._parsed.audio) if self._parsed else 0,
            "lyrics_count": len(self._parsed.lyrics) if self._parsed else 0,
            "updated_at": self._fetched_at or None,
        }


fkcensor_index = FkCensorIndex()


async def fetch_fkcensor_lyrics(
    ym_id: str | None,
    *,
    artist: str | None = None,
    title: str | None = None,
) -> str | None:
    """Fetch raw uncensored `.lrc` text by Yandex ID or `(artist, title)` if present in FkCensorData."""
    url = await fkcensor_index.get_lyrics_url(ym_id, artist=artist, title=title)
    if not url:
        return None
    async with make_client(headers={"User-Agent": UA}, timeout=20) as client:
        resp = await client.get(url)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        text = resp.text.strip()
        return text or None


class FkCensorProvider:
    """Download/stream provider backed by `FkCensorData` uncensored audio replacements."""

    name = "fkcensor"

    def __init__(self, index: FkCensorIndex | None = None) -> None:
        self._index = index or fkcensor_index
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = make_client(headers={"User-Agent": UA}, timeout=60)
        return self._client

    async def search(self, q: TrackQuery, limit: int = 10) -> list[Candidate]:
        if not get_settings().cfg.sources.fkcensor_enabled:
            return []
        if not q.yandex_id and not (q.artist and q.title):
            return []
        entry = await self._index.get_audio(
            q.yandex_id,
            artist=q.artist,
            title=q.title,
            duration_s=q.duration_s,
        )
        if entry is None:
            return []
        dur_s = round(entry.duration_ms / 1000) if entry.duration_ms else q.duration_s
        return [
            Candidate(
                provider=self.name,
                provider_id=entry.ym_id,
                artist=q.artist,
                title=q.title,
                duration_s=dur_s,
                bitrate_kbps=320,
                explicit=True,
                page_url=f"https://music.yandex.ru/track/{entry.ym_id}",
                download_url=entry.url,
                album=q.album,
                extra={
                    "source": "fkcensor",
                    "uncensored": True,
                    "reupload": True,
                    "yandex_id": entry.ym_id,
                },
            )
        ][:limit]

    async def enrich(self, c: Candidate) -> Candidate:
        return c

    async def _download_url(self, c: Candidate) -> str:
        if c.download_url:
            return c.download_url
        entry = await self._index.get_audio(c.provider_id)
        if entry is None:
            raise ProviderError(f"fkcensor: track {c.provider_id} no longer in index")
        return entry.url

    async def fetch(self, c: Candidate, dest_dir: Path, on_progress: ProgressCb | None = None) -> Path:
        url = await self._download_url(c)
        dest_dir.mkdir(parents=True, exist_ok=True)
        try:
            async with self._http().stream("GET", url) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                ct = resp.headers.get("content-type")
                tmp = dest_dir / f"fkcensor-{c.provider_id}.part"
                head = bytearray()
                got = 0
                with tmp.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(65536):
                        if len(head) < 32:
                            head.extend(chunk[: 32 - len(head)])
                        fh.write(chunk)
                        got += len(chunk)
                        if on_progress and total > 0:
                            on_progress(min(1.0, got / total))
                if got == 0:
                    tmp.unlink(missing_ok=True)
                    raise ProviderError(f"fkcensor: empty file for {c.provider_id}")
                ext = _sniff_audio_ext(bytes(head), ct, url)
                final = dest_dir / f"fkcensor-{c.provider_id}{ext}"
                tmp.replace(final)
                if on_progress:
                    on_progress(1.0)
                return final
        except EXTERNAL_ERRORS as exc:
            raise ProviderError(f"fkcensor download failed: {exc}") from exc

    async def stream(self, c: Candidate) -> StreamSource:
        url = await self._download_url(c)
        return StreamSource(url=url, client=self._http(), media_type="audio/mpeg")

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
