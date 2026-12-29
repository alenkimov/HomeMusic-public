"""A library track on music services: its ids there (`models.TrackLink`) and the links made of them («Поделиться
ссылкой»).

An import names every track by the service's own id (Spotify, Yandex Music), and so do the sources of mixes
(YouTube Music), remembered in
`source_map` against the catalog. `collect` copies those to the track, so they outlive the import they came with.
Deezer's id and the page the file was downloaded from are the track's own columns and are read from there.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.identity import matched_track
from app.catalog.models import CatalogNotFound
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS, ServiceError, explain
from app.library import files
from app.library.tracks import dz_id
from app.library.versions import label_of
from app.lyrics.service import track_of
from app.matching.normalize import fingerprint
from app.models.base import utcnow
from app.models.library import Track, TrackIsrc, TrackLink
from app.services import svc

log = logging.getLogger(__name__)

TITLES = {"spotify": "Spotify", "yandex": "Яндекс Музыка", "ytm": "YouTube Music", "deezer": "Deezer",
          "youtube": "YouTube", "soundcloud": "SoundCloud", "hitmoz": "hitmoz", "hitmos_fm": "hitmos.fm"}
URLS = {"spotify": "https://open.spotify.com/track/{}", "yandex": "https://music.yandex.ru/track/{}",
        "ytm": "https://music.youtube.com/watch?v={}", "deezer": "https://www.deezer.com/track/{}"}
ORDER = ["spotify", "yandex", "ytm", "deezer", "youtube", "soundcloud", "hitmoz", "hitmos_fm"]
YOUTUBE_ID = re.compile(r"(?:youtube\.com/watch\?(?:.*&)?v=|youtu\.be/)([\w-]{11})")

# Copy provider IDs from matched import rows. Local tracks have synthetic IDs and no catalog link.
FROM_IMPORTS = """
insert into track_links (track_id, service, external_id, created_at)
select it.track_id, i.source, it.external_id, :now
from import_items it join imports i on i.id = it.import_id join import_collections c on c.id = it.collection_id
where it.track_id is not null and c.kind in ('likes', 'playlist', 'dislikes') and strpos(it.external_id, ':') = 0
"""
# A service id that is surely a catalog track the library has.
FROM_SOURCE_MAP = """
insert into track_links (track_id, service, external_id, created_at)
select t.id, m.source, m.external_id, :now
from source_map m join tracks t on m.ref = t.ref
where m.kind = 'track' and m.match = 'exact' and t.ref is not null
"""


async def collect(s: AsyncSession, track_id: int | None = None) -> None:
    """Copy the service ids the Hub has come across to the tracks (to one track, or to all). An id a track has
    already stays."""
    params: dict[str, Any] = {"now": utcnow()}
    only_imports = only_map = ""
    if track_id is not None:
        params["t"] = track_id
        only_imports, only_map = " and it.track_id = :t", " and t.id = :t"
    await s.execute(text(FROM_IMPORTS + only_imports + " on conflict do nothing"), params)
    await s.execute(text(FROM_SOURCE_MAP + only_map + " on conflict do nothing"), params)


_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _public_http_origin(raw: str) -> str | None:
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host or host in _LOCAL_HOSTS:
        return None
    return raw.rstrip("/")


def public_origin() -> str | None:
    """Public HTTPS origin of this Hub (from `PUBLIC_HUB_URL` or `PUBLIC_DOMAIN`), or None if not configured."""
    cfg = get_settings()
    if raw := (cfg.public_hub_url or "").strip():
        return _public_http_origin(raw)
    domain = (cfg.public_domain or "").strip().rstrip("/")
    if not domain:
        return None
    candidate = domain if domain.startswith(("http://", "https://")) else f"https://{domain}"
    return _public_http_origin(candidate)


def open_url(*, deezer: str | None = None, isrc: str | None = None, spotify: str | None = None,
             artist: str | None = None, title: str | None = None, album: str | None = None,
             version_label: str | None = None) -> str | None:
    """Direct «HomeMusic» link of a track (`/open?...` on this server's public domain — triggers Android App Links
    directly without an intermediate redirect page)."""
    base = public_origin()
    fields = {"dz": deezer, "isrc": isrc, "sp": spotify, "a": artist, "t": title, "al": album, "v": version_label}
    fields = {k: str(v).strip()[:200] for k, v in fields.items() if v and str(v).strip()}
    if not base or not (fields.keys() & {"dz", "isrc", "sp", "t"}):
        return None
    return f"{base}/open?{urlencode(fields)}"


def playlist_open_url(playlist_id: int) -> str | None:
    """Direct «HomeMusic» link of a Hub playlist (`/open?pl=<id>` — triggers Android App Links and web routing)."""
    base = public_origin()
    if not base or playlist_id <= 0:
        return None
    return f"{base}/open?{urlencode({'pl': str(playlist_id)})}"


def album_open_url(*, album_ref: str | None = None, nd_album_id: str | None = None) -> str | None:
    """Direct «HomeMusic» link of a catalog/library album (`/open?album=<ref>` or `/open?nd_album=<id>`)."""
    base = public_origin()
    if not base:
        return None
    if ref := (album_ref or "").strip():
        return f"{base}/open?{urlencode({'album': ref[:128]})}"
    if nd := (nd_album_id or "").strip():
        return f"{base}/open?{urlencode({'nd_album': nd[:128]})}"
    return None


def of_ids(ids: dict[str, str], urls: dict[str, str] | None = None, homemusic: str | None = None) -> dict[str, Any]:
    """`ids`: service -> the track's id there; `urls`: service -> a ready link."""
    urls = {**{k: URLS[k].format(v) for k, v in ids.items() if k in URLS}, **(urls or {})}
    return {"links": [{"service": k, "title": TITLES[k], "url": urls[k]} for k in ORDER if k in urls],
            "homemusic": (homemusic if homemusic is not None
                          else open_url(deezer=ids.get("deezer"), spotify=ids.get("spotify"))) or None}


_COLLECT_TTL_S = 300.0
_collected_at: dict[int, float] = {}


async def of_track(s: AsyncSession, track: Track) -> dict[str, Any]:
    spotify = await spotify_id(s, track=track)
    now = time.monotonic()
    if _collected_at.get(track.id, 0.0) <= now:
        await collect(s, track.id)
        if len(_collected_at) > 4096:
            _collected_at.clear()
        _collected_at[track.id] = now + _COLLECT_TTL_S
    ids = dict((await s.execute(select(TrackLink.service, TrackLink.external_id)
                                .where(TrackLink.track_id == track.id))).all())
    ids = {k: v for k, v in ids.items() if k in TITLES}
    if dz_id(track.ref):
        ids["deezer"] = str(dz_id(track.ref))
    if spotify:
        ids["spotify"] = spotify
    return of_ids(ids, await _of_files(s, track.id, ids),
                  open_url(deezer=ids.get("deezer"), isrc=track.isrc, spotify=ids.get("spotify"),
                           artist=track.artist, title=track.title, album=track.album,
                           version_label=await label_of(s, track.id)) or "")


async def _of_files(s: AsyncSession, track_id: int, ids: dict[str, str]) -> dict[str, str]:
    """Where the track's files were downloaded from (the main one first): Yandex Music (when no id of it is known
    else), YouTube, SoundCloud, hitmoz, hitmos.fm — the very page."""
    urls: dict[str, str] = {}
    for file in await files.of_track(s, track_id):
        src = file.source_url or ""
        if not src.startswith("https://"):
            continue
        if m := YOUTUBE_ID.search(src):
            service, url = "youtube", f"https://www.youtube.com/watch?v={m.group(1)}"
        elif "soundcloud.com/" in src:
            service, url = "soundcloud", src
        elif "music.yandex." in src:
            service, url = "yandex", src
        elif file.source in ("hitmoz", "hitmos_fm"):
            service, url = file.source, src
        else:
            continue
        if service not in ids:
            urls.setdefault(service, url)
    return urls


async def spotify_id(s: AsyncSession, *, track: Track | None = None, ref: str | None = None) -> str | None:
    """Find and remember a Spotify identity for the exact recording."""

    ref = track.ref if track and track.ref else ref
    if ref and ref.startswith("sp:"):
        return ref[3:]
    if track is not None:
        known = await s.get(TrackLink, (track.id, "spotify"))
        if known is not None:
            return known.external_id
        if external := (track.catalog or {}).get("spotify_id"):
            return external
    if svc.spotify is None or (track is None and not ref):
        return None
    try:
        async with asyncio.timeout(2.5):
            subject = track if track is not None else await svc.track(ref)
            result = await svc.spotify.search(f"{subject.artist} {subject.title}", kinds=("track",), limit=12)
            match = matched_track(subject, result.tracks)
    except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as error:
        log.info("Spotify track link %s unavailable: %r", ref, error)
        return None
    if match is None:
        return None
    if track is not None:
        await s.execute(insert(TrackLink).values(track_id=track.id, service="spotify", external_id=match.id,
                                                created_at=utcnow()).on_conflict_do_nothing())
    return match.id


_SPOTIFY_CHECKED_REFRESH_TTL = timedelta(days=1)
SPOTIFY_POSITIVE_TTL = timedelta(hours=24)
SPOTIFY_NEGATIVE_API_TTL = timedelta(hours=24)
SPOTIFY_NEGATIVE_WORKER_TTL = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class _TrackSnapshot:
    title: str
    artist: str
    ref: str | None
    isrc: str | None
    version: str | None
    explicit: bool | None
    duration_s: int | None
    album: str | None


def _int_or_none(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _parse_checked_at(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo is not None else dt


async def save_track_spotify_stats(
    s: AsyncSession,
    *,
    nd_song_id: str | None = None,
    ref: str | None = None,
    track_id: int | None = None,
    spotify_id: str | None,
    spotify_plays: int | None,
) -> None:
    """Persist Spotify ID, play count, and check timestamp on `Track.catalog` only when changed."""
    track = await s.get(Track, track_id) if track_id is not None else await track_of(s, nd_song_id=nd_song_id, ref=ref)
    if track is None:
        return
    cat: dict[str, object] = dict(track.catalog or {})
    changed = False
    if spotify_id and cat.get("spotify_id") != spotify_id:
        cat["spotify_id"] = spotify_id
        changed = True
    if spotify_plays is not None and spotify_plays >= 0:
        plays_int = int(spotify_plays)
        if cat.get("spotify_plays") != plays_int:
            cat["spotify_plays"] = plays_int
            changed = True
    now = utcnow()
    prev_checked = _parse_checked_at(cat.get("spotify_checked_at"))
    if not changed and prev_checked is not None and (now - prev_checked) < _SPOTIFY_CHECKED_REFRESH_TTL:
        return
    cat["spotify_checked_at"] = now.isoformat()
    track.catalog = cat
    await s.commit()


async def fetch_and_cache_spotify_track_stats(
    *,
    track_id: int | None = None,
    nd_song_id: str | None = None,
    ref: str | None = None,
    negative_ttl: timedelta = SPOTIFY_NEGATIVE_API_TTL,
    errors: list[ServiceError] | None = None,
) -> tuple[str | None, int | None, bool]:
    """Fetch Spotify ID and play count without holding a DB session across network calls.

    Returns `(spotify_id, spotify_plays, newly_persisted)`. Transient failures skip updating
    `spotify_checked_at` so retries are not silenced.
    """
    tid: int | None = None
    eff_ref: str | None = ref
    sp_id: str | None = None
    prev_sp_id: str | None = None
    prev_plays: int | None = None
    subject: _TrackSnapshot | None = None

    async with session_scope() as s:
        track = await s.get(Track, track_id) if track_id is not None else await track_of(s, nd_song_id=nd_song_id, ref=ref)
        if track is not None:
            tid = track.id
            eff_ref = track.ref or ref
            cat = dict(track.catalog or {})
            raw_sp_id = cat.get("spotify_id")
            prev_sp_id = raw_sp_id.strip() if isinstance(raw_sp_id, str) and raw_sp_id.strip() else None
            prev_plays = _int_or_none(cat.get("spotify_plays"))
            checked_at = _parse_checked_at(cat.get("spotify_checked_at"))
            subject = _TrackSnapshot(
                title=track.title,
                artist=track.artist,
                ref=track.ref,
                isrc=track.isrc,
                version=track.version,
                explicit=track.explicit,
                duration_s=track.duration_s,
                album=track.album,
            )
            if eff_ref and eff_ref.startswith("sp:"):
                sp_id = eff_ref[3:]
            else:
                known = await s.get(TrackLink, (track.id, "spotify"))
                sp_id = known.external_id if known is not None else prev_sp_id
            now = utcnow()
            if checked_at is not None:
                if prev_plays is not None and (now - checked_at) < SPOTIFY_POSITIVE_TTL:
                    return sp_id or prev_sp_id, prev_plays, False
                if prev_plays is None and (now - checked_at) < negative_ttl:
                    return sp_id, None, False
        elif eff_ref and eff_ref.startswith("sp:"):
            sp_id = eff_ref[3:]

    if svc.spotify is None:
        return sp_id, prev_plays, False

    transient = False
    found_new_link = False
    if not sp_id and (subject is not None or eff_ref):
        try:
            async with asyncio.timeout(2.5):
                target = subject if subject is not None else await svc.track(eff_ref or "")
                result = await svc.spotify.search(f"{target.artist} {target.title}", kinds=("track",), limit=12)
                match = matched_track(target, result.tracks)
            if match is not None:
                sp_id = match.id
                found_new_link = True
        except CatalogNotFound:
            sp_id = None
        except (*EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as exc:
            transient = True
            err = explain(exc, "spotify")
            if err.retryable and errors is not None:
                errors.append(err)
            log.info("Spotify track link %s unavailable: %r", eff_ref, exc)

    plays: int | None = None
    if sp_id and not transient:
        try:
            plays = (await svc.spotify.track(sp_id)).spotify_plays
        except CatalogNotFound:
            plays = None
        except (*EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as exc:
            transient = True
            err = explain(exc, "spotify")
            if err.retryable and errors is not None:
                errors.append(err)
            log.info("Spotify track %s plays unavailable: %r", sp_id, exc)

    if transient or tid is None:
        return sp_id, (prev_plays if transient else plays), False

    async with session_scope() as s:
        if found_new_link and sp_id:
            await s.execute(
                insert(TrackLink)
                .values(track_id=tid, service="spotify", external_id=sp_id, created_at=utcnow())
                .on_conflict_do_nothing()
            )
        await save_track_spotify_stats(s, track_id=tid, spotify_id=sp_id, spotify_plays=plays)

    newly_persisted = (plays is not None and plays >= 0 and prev_plays != int(plays)) or (
        bool(sp_id) and prev_sp_id != sp_id
    )
    return sp_id, plays, newly_persisted


async def find(s: AsyncSession, *, deezer: str | None = None, isrc: str | None = None, spotify: str | None = None,
               artist: str | None = None, title: str | None = None) -> Track | None:
    """The library track a «HomeMusic» link names: by its catalog id, its Spotify id, its ISRC, then by the names."""

    here = Track.nd_song_id.is_not(None)
    queries = []
    if deezer:
        queries.append(select(Track).where(here, Track.ref == f"dz:{deezer}"))
    if spotify:
        queries.append(select(Track).where(here, Track.ref == f"sp:{spotify}"))
        queries.append(select(Track).join(TrackLink, TrackLink.track_id == Track.id)
                       .where(here, TrackLink.service == "spotify", TrackLink.external_id == spotify))
    if isrc:
        code = isrc.upper().replace("-", "")
        known = select(TrackIsrc.track_id).where(TrackIsrc.isrc == code, TrackIsrc.censored.is_(False))
        queries.append(select(Track).where(here, (Track.isrc == code) | Track.id.in_(known)))
    if artist and title and not spotify:
        queries.append(select(Track).where(here, Track.fingerprint == fingerprint(artist, title)))
    for q in queries:
        track = (await s.execute(q.order_by(Track.id.desc()).limit(1))).scalar_one_or_none()
        if track is not None:
            return track
    return None
