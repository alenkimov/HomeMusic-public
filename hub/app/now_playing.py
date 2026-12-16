"""Public read-only «Now Playing» status state, personal tokens, and safe cover loading.

Stores per-user read-only tokens inside the existing `app_settings` table (key `now_playing:<user_id>`)
so zero database migrations are required. Live playback state is kept in memory with a short TTL and
automatically falls back to the user's most recent track from listening history when idle.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import covers
from app.library import covers_kept, tagger
from app.library.importer import album_reldir
from app.library.layout import library_abs
from app.models.library import Album, CoverVariant, Track, TrackFile
from app.models.plays import ListenHistory, PlayEvent
from app.models.system import AppSetting

log = logging.getLogger(__name__)

SETTINGS_PREFIX = "now_playing:"
LIVE_TTL_S = 150.0

_ALBUM_COVER_RE = re.compile(r"^/api/library/albums/(\d+)/cover$")
_TRACK_COVER_RE = re.compile(r"^/api/library/tracks/(\d+)/cover$")
_VARIANT_COVER_RE = re.compile(r"^/api/library/covers/(\d+)/image$")


@dataclass(slots=True)
class NowPlayingConfig:
    enabled: bool
    token: str


@dataclass(slots=True)
class LiveTrack:
    user_id: int
    playing: bool
    artist: str
    title: str
    album: str | None
    cover_url: str | None
    track_id: int | None
    ref: str | None
    position_s: float
    duration_s: float | None
    updated_mono: float
    updated_at: datetime
    source: str


@dataclass(slots=True)
class StatusView:
    playing: bool
    artist: str | None
    title: str | None
    album: str | None
    cover_source: str | None
    track_id: int | None
    position_s: float | None
    duration_s: float | None
    updated_at: datetime | None
    played_at: datetime | None
    source: str | None

    @property
    def cover_hash(self) -> str | None:
        key = self.cover_source or (f"track:{self.track_id}" if self.track_id else "")
        if not key:
            return None
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


_live: dict[int, LiveTrack] = {}
_token_to_user: dict[str, int] = {}


def clear_memory_state() -> None:
    """Reset in-memory state (used by unit tests)."""
    _live.clear()
    _token_to_user.clear()


def latest_live_for_tray(preferred_user_ids: set[int] | None = None) -> dict[str, object] | None:
    """Return the active live track (preferring server owner/admin users) for local tray monitor & Discord RPC."""
    now_mono = monotonic()
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    candidates: list[tuple[bool, float, LiveTrack]] = []
    for uid, item in list(_live.items()):
        age = now_mono - item.updated_mono
        if age > LIVE_TTL_S:
            _live.pop(uid, None)
            continue
        if not item.playing:
            continue
        is_pref = bool(preferred_user_ids and uid in preferred_user_ids)
        candidates.append((is_pref, item.updated_mono, item))
    if not candidates:
        return None
    candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
    item = candidates[0][2]
    age = max(0.0, now_mono - item.updated_mono)
    pos = item.position_s + age
    if item.duration_s is not None and item.duration_s > 0:
        pos = min(pos, item.duration_s)
    started_at_ms = max(0, now_ms - int(pos * 1000))
    ends_at_ms = started_at_ms + int(item.duration_s * 1000) if (item.duration_s and item.duration_s > 0) else None
    return {
        "playing": True,
        "title": item.title,
        "artist": item.artist,
        "album": item.album,
        "position_s": round(pos, 1),
        "duration_s": round(item.duration_s, 1) if item.duration_s else None,
        "started_at_ms": started_at_ms,
        "ends_at_ms": ends_at_ms,
    }


def _settings_key(user_id: int) -> str:
    return f"{SETTINGS_PREFIX}{user_id}"


def _new_token() -> str:
    return secrets.token_urlsafe(24)


def _drop_user_tokens(user_id: int) -> None:
    for tok, uid in list(_token_to_user.items()):
        if uid == user_id:
            _token_to_user.pop(tok, None)


def _parse_config(raw: dict[str, object] | None) -> NowPlayingConfig | None:
    if not isinstance(raw, dict):
        return None
    token = raw.get("token")
    if not isinstance(token, str) or not token.strip():
        return None
    return NowPlayingConfig(enabled=bool(raw.get("enabled", False)), token=token)


async def get_config(s: AsyncSession, user_id: int) -> NowPlayingConfig:
    """Return the user's Now Playing status config, lazily creating a disabled token if absent."""
    row = await s.get(AppSetting, _settings_key(user_id))
    cfg = _parse_config(row.value_json if row else None)
    if cfg is not None:
        if cfg.enabled:
            _token_to_user[cfg.token] = user_id
        return cfg
    cfg = NowPlayingConfig(enabled=False, token=_new_token())
    if row is None:
        s.add(AppSetting(key=_settings_key(user_id), value_json={"enabled": False, "token": cfg.token}))
    else:
        row.value_json = {"enabled": False, "token": cfg.token}
    await s.commit()
    return cfg


async def update_config(
    s: AsyncSession,
    user_id: int,
    *,
    enabled: bool | None = None,
    regenerate: bool = False,
) -> NowPlayingConfig:
    """Toggle public status access and/or rotate the user's personal read-only token."""
    row = await s.get(AppSetting, _settings_key(user_id))
    current = _parse_config(row.value_json if row else None)
    next_enabled = current.enabled if (enabled is None and current is not None) else bool(enabled)
    next_token = _new_token() if (regenerate or current is None) else current.token
    payload = {"enabled": next_enabled, "token": next_token}
    if row is None:
        s.add(AppSetting(key=_settings_key(user_id), value_json=payload))
    else:
        row.value_json = payload
    await s.commit()
    _drop_user_tokens(user_id)
    if next_enabled:
        _token_to_user[next_token] = user_id
    return NowPlayingConfig(enabled=next_enabled, token=next_token)


async def resolve_token(s: AsyncSession, token: str) -> int | None:
    """Resolve a public status token to its `user_id` if enabled; otherwise return None."""
    clean = token.strip()
    if not clean or len(clean) > 128:
        return None
    cached_uid = _token_to_user.get(clean)
    if cached_uid is not None:
        row = await s.get(AppSetting, _settings_key(cached_uid))
        cfg = _parse_config(row.value_json if row else None)
        if cfg is not None and cfg.enabled and secrets.compare_digest(cfg.token, clean):
            return cached_uid
        _token_to_user.pop(clean, None)
        return None
    rows = (
        await s.execute(select(AppSetting).where(AppSetting.key.like(f"{SETTINGS_PREFIX}%")))
    ).scalars().all()
    for row in rows:
        cfg = _parse_config(row.value_json)
        if cfg is None or not cfg.enabled:
            continue
        suffix = row.key.removeprefix(SETTINGS_PREFIX)
        if not suffix.isdigit():
            continue
        uid = int(suffix)
        _token_to_user[cfg.token] = uid
        if secrets.compare_digest(cfg.token, clean):
            return uid
    return None


def report_live(
    user_id: int,
    *,
    playing: bool,
    artist: str | None = None,
    title: str | None = None,
    album: str | None = None,
    cover_url: str | None = None,
    track_id: int | None = None,
    ref: str | None = None,
    position_s: float | None = None,
    duration_s: float | None = None,
    source: str = "web",
    cleared: bool = False,
) -> None:
    """Record live player state from an authenticated client."""
    if cleared or not (title and title.strip()):
        _live.pop(user_id, None)
        return
    clean_pos = max(0.0, float(position_s)) if position_s is not None else 0.0
    clean_dur = float(duration_s) if (duration_s is not None and duration_s > 0) else None
    if clean_dur is not None:
        clean_pos = min(clean_pos, clean_dur)
    _live[user_id] = LiveTrack(
        user_id=user_id,
        playing=bool(playing),
        artist=(artist or "").strip(),
        title=title.strip(),
        album=(album or "").strip() or None,
        cover_url=(cover_url or "").strip() or None,
        track_id=track_id if (track_id and track_id > 0) else None,
        ref=(ref or "").strip() or None,
        position_s=clean_pos,
        duration_s=clean_dur,
        updated_mono=monotonic(),
        updated_at=datetime.now(UTC),
        source=(source or "web").strip()[:32] or "web",
    )


def _live_status(user_id: int) -> StatusView | None:
    item = _live.get(user_id)
    if item is None:
        return None
    age = monotonic() - item.updated_mono
    if age > LIVE_TTL_S:
        _live.pop(user_id, None)
        return None
    pos = item.position_s
    if item.playing:
        pos = pos + max(0.0, age)
        if item.duration_s is not None:
            pos = min(pos, item.duration_s)
    return StatusView(
        playing=item.playing,
        artist=item.artist or None,
        title=item.title,
        album=item.album,
        cover_source=item.cover_url,
        track_id=item.track_id,
        position_s=round(pos, 1),
        duration_s=round(item.duration_s, 1) if item.duration_s is not None else None,
        updated_at=item.updated_at,
        played_at=item.updated_at,
        source=item.source,
    )


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


async def _last_played_status(s: AsyncSession, user_id: int) -> StatusView | None:
    ev = (
        await s.execute(
            select(PlayEvent)
            .where(
                PlayEvent.user_id == user_id,
                PlayEvent.target_type == "track",
                PlayEvent.kind.in_(("finish", "start", "skip")),
                PlayEvent.superseded_scrobble.is_(False),
            )
            .order_by(desc(PlayEvent.ts), desc(PlayEvent.id))
            .limit(1)
        )
    ).scalar_one_or_none()
    if ev is not None:
        track = await s.get(Track, ev.track_id) if ev.track_id else None
        meta = ev.track_metadata if isinstance(ev.track_metadata, dict) else {}
        title = (track.title if track else None) or str(meta.get("title") or "").strip() or None
        artist = (track.artist if track else None) or str(meta.get("artist") or "").strip() or None
        album = (track.album if track else None) or str(meta.get("album") or "").strip() or None
        cover_src = str(meta.get("cover_url") or "").strip() or None
        if cover_src is None and track is not None and track.album_id:
            cover_src = f"/api/library/albums/{track.album_id}/cover"
        dur = (
            float(ev.duration_s)
            if ev.duration_s and ev.duration_s > 0
            else (float(track.duration_s) if track and track.duration_s else None)
        )
        if title:
            ts = _as_utc(ev.ts)
            return StatusView(
                playing=False,
                artist=artist,
                title=title,
                album=album,
                cover_source=cover_src,
                track_id=track.id if track else ev.track_id,
                position_s=None,
                duration_s=round(dur, 1) if dur is not None else None,
                updated_at=ts,
                played_at=ts,
                source=ev.client or None,
            )

    hist = (
        await s.execute(
            select(ListenHistory)
            .where(ListenHistory.user_id == user_id)
            .order_by(desc(ListenHistory.ts), desc(ListenHistory.id))
            .limit(1)
        )
    ).scalar_one_or_none()
    if hist is not None and hist.title:
        ts = _as_utc(hist.ts)
        return StatusView(
            playing=False,
            artist=hist.artist or None,
            title=hist.title,
            album=None,
            cover_source=None,
            track_id=None,
            position_s=None,
            duration_s=None,
            updated_at=ts,
            played_at=ts,
            source="history",
        )
    return None


async def current_status(s: AsyncSession, user_id: int) -> StatusView:
    """Current live playback status, or fallback to last played track when idle."""
    live = _live_status(user_id)
    if live is not None:
        return live
    last = await _last_played_status(s, user_id)
    if last is not None:
        return last
    return StatusView(
        playing=False,
        artist=None,
        title=None,
        album=None,
        cover_source=None,
        track_id=None,
        position_s=None,
        duration_s=None,
        updated_at=None,
        played_at=None,
        source=None,
    )


async def _load_album_cover(s: AsyncSession, album_id: int, size: int | None) -> tuple[bytes, str] | None:
    album = await s.get(Album, album_id)
    if album is None:
        return None
    p = library_abs(album_reldir(album)) / "cover.jpg"
    if p.is_file():
        key = f"{p}:{p.stat().st_mtime_ns}"

        async def load() -> bytes | None:
            return await asyncio.to_thread(p.read_bytes)
    else:
        first_path = (
            await s.execute(
                select(TrackFile.path)
                .join(Track, TrackFile.track_id == Track.id)
                .where(Track.album_id == album.id, TrackFile.main.is_(True))
                .limit(1)
            )
        ).scalar_one_or_none()
        f = library_abs(first_path) if first_path else None
        if f is None or not f.is_file():
            return None
        key = f"{f}:{f.stat().st_mtime_ns}"

        async def load() -> bytes | None:
            return await asyncio.to_thread(tagger.read_cover, f)

    data = await (covers.sized(key, size, load) if size else load())
    if not data:
        return None
    return data, "image/jpeg" if size else covers.image_type(data)


async def _load_track_cover(s: AsyncSession, track_id: int, size: int | None) -> tuple[bytes, str] | None:
    key = await covers_kept.track_cover_key(s, track_id)
    if key:
        async def load() -> bytes | None:
            return await covers_kept.track_cover(s, track_id)

        data = await (covers.sized(f"track:{track_id}:{key}", size, load) if size else load())
        if data:
            return data, "image/jpeg" if size else covers.image_type(data)
    track = await s.get(Track, track_id)
    if track is not None and track.album_id:
        return await _load_album_cover(s, track.album_id, size)
    return None


async def _load_variant_cover(s: AsyncSession, variant_id: int, size: int | None) -> tuple[bytes, str] | None:
    variant = await s.get(CoverVariant, variant_id)
    if variant is None:
        return None

    async def load() -> bytes | None:
        return await covers_kept.image(variant)

    data = await (covers.sized(f"variant:{variant.sha}", size, load) if size else load())
    if not data:
        return None
    return data, "image/jpeg" if size else covers.image_type(data)


async def _load_external_cover(url: str, size: int | None) -> tuple[bytes, str] | None:
    if not covers.allowed(url):
        return None

    async def load() -> bytes | None:
        return await covers.fetch_cover(url)

    data = await (covers.sized(f"cdn:{url}", size, load) if size else load())
    if not data:
        return None
    return data, "image/jpeg" if size else covers.image_type(data)


async def load_cover_bytes(
    s: AsyncSession,
    cover_source: str | None,
    track_id: int | None = None,
    *,
    size: int | None = 128,
) -> tuple[bytes, str] | None:
    """Safely resolve internal Hub cover URLs or allowed catalog CDN URLs into image bytes."""
    if cover_source:
        raw = cover_source.strip()
        parsed = urlsplit(raw)
        path = parsed.path
        if m := _ALBUM_COVER_RE.match(path):
            got = await _load_album_cover(s, int(m.group(1)), size)
            if got is not None:
                return got
        elif m := _TRACK_COVER_RE.match(path):
            got = await _load_track_cover(s, int(m.group(1)), size)
            if got is not None:
                return got
        elif m := _VARIANT_COVER_RE.match(path):
            got = await _load_variant_cover(s, int(m.group(1)), size)
            if got is not None:
                return got
        elif path == "/api/covers":
            qs = parse_qs(parsed.query)
            nested = (qs.get("url") or [""])[0]
            if nested:
                got = await _load_external_cover(nested, size)
                if got is not None:
                    return got
        elif parsed.scheme == "https" and covers.allowed(raw):
            got = await _load_external_cover(raw, size)
            if got is not None:
                return got

    if track_id is not None:
        return await _load_track_cover(s, track_id, size)
    return None
