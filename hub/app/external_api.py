"""External Bot & App API domain logic (Telegram-ready audio, thumbnails, and unified search).

Kept free of `aiogram` and `app.api.*` imports so the split API process (`app.api.main_api`) stays lightweight.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from fastapi import HTTPException
from mutagen import MutagenError
from PIL import Image
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import covers, light, links, listen
from app.catalog.identity import matched_track
from app.catalog.models import STREAMING_CATALOGS, CatalogNotFound, split_ref
from app.catalog.track_records import catalog_track, remembered_track
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.library import covers_kept, tagger
from app.library.files import main_of
from app.library.importer import album_reldir
from app.library.layout import library_abs
from app.library.tracks import by_ref, dz_id, ids_by_songs
from app.library.versions import label_of
from app.models.accounts import User
from app.models.imports import Import, ImportCollection, ImportItem, SourceMap
from app.models.library import Album, Track, TrackLink
from app.schema import Schema
from app.search import catalog_search
from app.services import svc

log = logging.getLogger(__name__)

TELEGRAM_MAX_FILE_BYTES = 50 * 1024 * 1024
TELEGRAM_THUMB_PX = 320
TELEGRAM_THUMB_MAX_BYTES = 200 * 1024
TELEGRAM_AUDIO_SUFFIXES = frozenset({".mp3", ".m4a"})
LIGHT_WAIT_S = 120

MEDIA_TYPE_SUFFIX: dict[str, str] = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/m4a": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/ogg": ".opus",
    "audio/opus": ".opus",
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/flac": ".flac",
    "audio/aac": ".aac",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
}
SUFFIX_MEDIA_TYPE: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
}

_BAD_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class ExtSearchItemOut(Schema):
    ref: str
    title: str
    artist: str
    artists: list[str] = []
    album_title: str | None = None
    duration_s: int | None = None
    owned: bool = False
    codec: str | None = None
    bitrate_kbps: int | None = None
    cover_url: str | None = None
    audio_url: str
    resolve_url: str
    thumb_url: str


class ExtSearchOut(Schema):
    query: str
    items: list[ExtSearchItemOut] = []
    errors: list[str] = []


class ExtServiceLinkOut(Schema):
    service: str
    title: str
    url: str


class ExtResolvedTrackOut(Schema):
    ref: str
    title: str
    display_title: str
    version_label: str | None = None
    artist: str
    album_title: str | None = None
    duration_s: int | None = None
    filename: str
    media_type: str
    size_bytes: int
    transcoded: bool
    audio_url: str
    thumb_url: str
    open_url: str | None = None
    service_links: list[ExtServiceLinkOut] = []


_SHARE_LINK_SERVICES = frozenset({"spotify", "yandex", "ytm", "youtube", "soundcloud"})
_LINK_LOOKUP_TIMEOUT_S = 2.0


@dataclass(frozen=True, slots=True)
class PreparedTelegramAudio:
    path: Path
    suffix: str
    media_type: str
    size_bytes: int
    transcoded: bool
    is_light: bool


@dataclass(frozen=True, slots=True)
class ResolvedExtAudio:
    info: ExtResolvedTrackOut
    path: Path
    kind: str
    source: str | None


_PG_INT32_MAX = 2_147_483_647


def _parse_positive_int32(raw: str) -> int | None:
    if not raw or not raw.isascii() or not raw.isdigit():
        return None
    val = int(raw)
    return val if 1 <= val <= _PG_INT32_MAX else None


def parse_lib_track_id(ref: str | None) -> int | None:
    if not ref or not ref.startswith("lib:"):
        return None
    return _parse_positive_int32(ref[4:])


def normalize_ref(raw: str) -> str:
    """Normalize external API track references (`42` -> `lib:42`, `hitmoz:...` -> `hm:...`)."""
    ref = raw.strip()
    if not ref:
        raise HTTPException(400, "Не указан трек (ref)")
    if ref.isdigit() or ref.startswith("lib:"):
        digits = ref[4:] if ref.startswith("lib:") else ref
        tid = _parse_positive_int32(digits)
        if tid is None:
            raise HTTPException(400, "Неверный идентификатор трека")
        return f"lib:{tid}"
    if ref.startswith("hitmoz:") and ref[7:].strip():
        return f"hm:{ref[7:].strip()}"
    src, sep, ident = ref.partition(":")
    if not sep or not src.strip() or not ident.strip():
        raise HTTPException(400, "Неверный идентификатор трека")
    return f"{src.strip()}:{ident.strip()}"


def safe_filename(artist: str, title: str, suffix: str) -> str:
    base = f"{artist} - {title}" if artist else title
    cleaned = _BAD_FILENAME_RE.sub(" ", base).strip(" .")[:120] or "track"
    return f"{cleaned}{suffix.lower()}"


def content_disposition(filename: str) -> str:
    ascii_name = filename.encode("ascii", "replace").decode("ascii").replace("\\", "_").replace('"', "_")
    utf8_name = quote(filename, safe="!#$&+-.^_`|~")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}"


def audio_urls(ref: str) -> tuple[str, str, str]:
    qref = quote(ref, safe="")
    return (
        f"/api/ext/v1/audio?ref={qref}",
        f"/api/ext/v1/resolve?ref={qref}",
        f"/api/ext/v1/thumb?ref={qref}",
    )


async def prepare_telegram_audio_path(
    src: Path,
    ident: str,
    *,
    max_bytes: int | None = None,
    wait_s: float = LIGHT_WAIT_S,
    media_type_hint: str | None = None,
) -> PreparedTelegramAudio:
    """Return a Telegram Bot API-compatible `.mp3` or AAC `.m4a` file strictly within `max_bytes`.

    Shared single path for both `/api/telegram/*` and `/api/ext/v1/*`.
    """
    limit = TELEGRAM_MAX_FILE_BYTES if max_bytes is None else max_bytes
    stat = await asyncio.to_thread(src.stat)
    oversize = stat.st_size > limit
    suffix = src.suffix.lower()
    if not suffix and media_type_hint:
        mime = media_type_hint.split(";", 1)[0].strip().lower()
        suffix = MEDIA_TYPE_SUFFIX.get(mime, "")
    if not suffix:
        probed_codec = await light.codec(src, ident)
        if probed_codec == "mp3":
            suffix = ".mp3"

    needs_transcode = oversize or suffix not in TELEGRAM_AUDIO_SUFFIXES
    if not needs_transcode and suffix == ".m4a":
        probed_codec = await light.codec(src, ident)
        if probed_codec not in (None, "aac", "mp3"):
            needs_transcode = True

    if not needs_transcode:
        return PreparedTelegramAudio(
            path=src,
            suffix=suffix,
            media_type=SUFFIX_MEDIA_TYPE[suffix],
            size_bytes=stat.st_size,
            transcoded=False,
            is_light=False,
        )

    encodings = (light.AAC,) if oversize else (light.PLAYABLE, light.AAC)
    last_err: Exception | None = None
    for enc in encodings:
        try:
            copy = await asyncio.wait_for(light.convert(src, ident, enc), timeout=wait_s)
        except (RuntimeError, OSError, TimeoutError) as e:
            last_err = e
            log.warning("telegram audio: %s conversion of %s failed: %r", enc.name, src.name, e)
            continue
        copy_size = (await asyncio.to_thread(copy.stat)).st_size
        if copy_size <= limit:
            return PreparedTelegramAudio(
                path=copy,
                suffix=".m4a",
                media_type="audio/mp4",
                size_bytes=copy_size,
                transcoded=True,
                is_light=oversize,
            )

    if oversize:
        raise HTTPException(413, "Файл больше 50 МБ — Telegram не принимает такие от ботов")
    raise HTTPException(502, "Не удалось подготовить аудиофайл для Telegram") from last_err


def telegram_thumbnail(cover: bytes | None) -> bytes | None:
    """Convert raw cover bytes to a baseline RGB JPEG `<= 320x320 px` and `<= 200 KB` for Telegram `sendAudio`."""
    if not cover:
        return None
    try:
        with Image.open(io.BytesIO(cover)) as opened:
            rgb = opened.convert("RGB")
        for side in (TELEGRAM_THUMB_PX, 240, 160):
            img = rgb.copy()
            img.thumbnail((side, side), Image.Resampling.LANCZOS)
            for quality in (85, 75, 65, 55, 45, 35, 25):
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=quality, optimize=True, progressive=False)
                data = buf.getvalue()
                if len(data) <= TELEGRAM_THUMB_MAX_BYTES:
                    return data
        return None
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        log.info("telegram thumbnail conversion failed: %r", e)
        return None


async def search_tracks(
    s: AsyncSession,
    user: User,
    q: str,
    limit: int = 10,
    *,
    include_personal: bool = True,
) -> ExtSearchOut:
    cleaned = q.strip()
    if not cleaned:
        raise HTTPException(400, "Пустой поисковый запрос")
    result = (
        await catalog_search(cleaned, user, s)
        if include_personal
        else await catalog_search(cleaned, user, s, include_personal=False)
    )
    items: list[ExtSearchItemOut] = []
    for t in result.tracks[:limit]:
        audio_url, resolve_url, thumb_url = audio_urls(t.ref)
        items.append(
            ExtSearchItemOut(
                ref=t.ref,
                title=t.title,
                artist=t.artist,
                artists=t.artists or ([t.artist] if t.artist else []),
                album_title=t.album_title,
                duration_s=t.duration_s,
                owned=bool(t.owned),
                codec=t.file.codec if t.file else None,
                bitrate_kbps=t.file.bitrate_kbps if t.file else None,
                cover_url=t.cover_small_url or t.cover_url,
                audio_url=audio_url,
                resolve_url=resolve_url,
                thumb_url=thumb_url,
            )
        )
    return ExtSearchOut(query=cleaned, items=items, errors=result.errors)


async def _find_track_readonly(s: AsyncSession, ref: str, nd_song_id: str | None = None) -> Track | None:
    if nd_song_id:
        mapped = await ids_by_songs(s, {nd_song_id})
        if (tid := mapped.get(nd_song_id)) is not None:
            return await s.get(Track, tid)
    return await by_ref(s, ref)


async def _resolve_album_title(ref: str, choice_query: dict | None, track: Track | None, album: Album | None) -> str | None:
    if album is not None and album.title:
        return album.title
    if track is not None and track.album:
        return track.album
    if isinstance(choice_query, dict):
        raw_album = choice_query.get("album_title") or choice_query.get("album")
        if isinstance(raw_album, str) and raw_album.strip():
            return raw_album.strip()
    if (hit := await remembered_track(ref)) is not None and hit.album_title:
        return hit.album_title
    try:
        src, _ = split_ref(ref)
    except ValueError:
        return None
    if src in STREAMING_CATALOGS:
        fetched = await catalog_track(ref)
        if fetched is not None and fetched.album_title:
            return fetched.album_title
    return None


async def _resolve_links_readonly(
    *,
    ref: str,
    track: Track | None,
    artist: str,
    title: str,
    album_title: str | None,
    version_label: str | None,
) -> tuple[str | None, list[ExtServiceLinkOut]]:
    ids: dict[str, str] = {}
    file_urls: dict[str, str] = {}
    isrc = track.isrc if track is not None else None
    eff_ref = (track.ref if track and track.ref else None) or ref
    try:
        src_prefix, ext_val = split_ref(eff_ref)
    except ValueError:
        src_prefix, ext_val = "", ""

    if src_prefix == "sp" and ext_val:
        ids["spotify"] = ext_val
    elif src_prefix == "ym" and ext_val:
        ids["yandex"] = ext_val
    elif src_prefix == "dz" and ext_val:
        ids["deezer"] = ext_val

    try:
        if track is not None:
            if dz_val := dz_id(track.ref):
                ids.setdefault("deezer", str(dz_val))
            cat = track.catalog if isinstance(track.catalog, dict) else {}
            sp_cat = cat.get("spotify_id")
            if isinstance(sp_cat, str) and sp_cat.strip():
                ids.setdefault("spotify", sp_cat.strip())

            async with session_scope() as s:
                tl_rows = (
                    await s.execute(
                        select(TrackLink.service, TrackLink.external_id).where(TrackLink.track_id == track.id)
                    )
                ).all()
                for svc_name, ext_id in tl_rows:
                    if svc_name in links.TITLES and ext_id:
                        ids[svc_name] = ext_id

                imp_rows = (
                    await s.execute(
                        select(Import.source, ImportItem.external_id)
                        .join(Import, Import.id == ImportItem.import_id)
                        .join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
                        .where(
                            ImportItem.track_id == track.id,
                            ImportCollection.kind.in_(("likes", "playlist", "dislikes")),
                        )
                    )
                ).all()
                for svc_name, ext_id in imp_rows:
                    if svc_name in links.TITLES and ext_id and ":" not in ext_id:
                        ids.setdefault(svc_name, ext_id)

                if track.ref:
                    sm_rows = (
                        await s.execute(
                            select(SourceMap.source, SourceMap.external_id).where(
                                SourceMap.kind == "track",
                                SourceMap.match == "exact",
                                SourceMap.ref == track.ref,
                            )
                        )
                    ).all()
                    for svc_name, ext_id in sm_rows:
                        if svc_name in links.TITLES and ext_id:
                            ids.setdefault(svc_name, ext_id)

                file_urls = await links.of_files(s, track.id, ids)

        if "spotify" not in ids and svc.spotify is not None and (artist or title):
            query_str = f"{artist} {title}".strip()
            subject = (
                track
                if track is not None
                else SimpleNamespace(
                    title=title,
                    artist=artist,
                    ref=eff_ref,
                    isrc=isrc,
                    version=version_label,
                    explicit=None,
                    duration_s=None,
                    album=album_title,
                )
            )
            try:
                async with asyncio.timeout(_LINK_LOOKUP_TIMEOUT_S):
                    found = await svc.spotify.search(query_str, kinds=("track",), limit=8)
                    matched = matched_track(subject, found.tracks)
                if matched is not None and matched.id:
                    ids["spotify"] = matched.id
            except (*EXTERNAL_ERRORS, CatalogNotFound, TimeoutError, ValueError, TypeError, KeyError) as exc:
                log.debug("external resolve: spotify link lookup skipped for %s: %r", ref, exc)

        hm_url = links.open_url(
            deezer=ids.get("deezer"),
            isrc=isrc,
            spotify=ids.get("spotify"),
            artist=artist,
            title=title,
            album=album_title,
            version_label=version_label,
        )
        built = links.of_ids(ids, file_urls, hm_url or "")
        raw_links = built.get("links")
        service_links = [
            ExtServiceLinkOut(
                service=str(item["service"]),
                title=str(item["title"]),
                url=str(item["url"]),
            )
            for item in (raw_links if isinstance(raw_links, list) else [])
            if isinstance(item, dict)
            and item.get("service") in _SHARE_LINK_SERVICES
            and item.get("title")
            and item.get("url")
        ]
        return hm_url, service_links
    except (*EXTERNAL_ERRORS, CatalogNotFound, SQLAlchemyError, TimeoutError, ValueError, TypeError, KeyError) as exc:
        log.info("external resolve: links unavailable for %s: %r", ref, exc)
        fallback_open = links.open_url(
            artist=artist,
            title=title,
            album=album_title,
            version_label=version_label,
        )
        return fallback_open, []


async def resolve_track(raw_ref: str, *, include_album_lookup: bool = True) -> ResolvedExtAudio:
    """Resolve and prepare an owned or ephemeral catalog track without creating DB rows or listener side-effects."""
    ref = normalize_ref(raw_ref)
    try:
        choice, src, ident, media_type_hint = await listen.materialize_file(ref)
    except listen.ListenError as e:
        raise HTTPException(e.status, str(e)) from e

    prep = await prepare_telegram_audio_path(src, ident, media_type_hint=media_type_hint)

    track: Track | None = None
    album: Album | None = None
    version_label: str | None = None
    async with session_scope() as s:
        track = await _find_track_readonly(s, choice.ref, choice.nd_song_id)
        if track is None and choice.ref != ref:
            track = await _find_track_readonly(s, ref)
        if track is not None:
            if track.album_id is not None:
                album = await s.get(Album, track.album_id)
            version_label = await label_of(s, track.id)

    title = (track.title if track and track.title else choice.title) or "Трек"
    display_title = f"{title} ({version_label})" if version_label else title
    artist = (track.artist if track and track.artist else choice.artist) or ""
    duration_s = track.duration_s if (track and track.duration_s is not None) else choice.duration_s
    album_title = (
        await _resolve_album_title(ref, choice.query, track, album)
        if include_album_lookup
        else (album.title if album else (track.album if track else None))
    )
    open_url: str | None = None
    service_links: list[ExtServiceLinkOut] = []
    if include_album_lookup:
        open_url, service_links = await _resolve_links_readonly(
            ref=ref,
            track=track,
            artist=artist,
            title=title,
            album_title=album_title,
            version_label=version_label,
        )
    filename = safe_filename(artist, title, prep.suffix)
    audio_url, _, thumb_url = audio_urls(ref)
    source = choice.candidate.provider if choice.candidate is not None else ("library" if choice.kind == "library" else None)

    return ResolvedExtAudio(
        info=ExtResolvedTrackOut(
            ref=ref,
            title=title,
            display_title=display_title,
            version_label=version_label,
            artist=artist,
            album_title=album_title,
            duration_s=duration_s,
            filename=filename,
            media_type=prep.media_type,
            size_bytes=prep.size_bytes,
            transcoded=prep.transcoded,
            audio_url=audio_url,
            thumb_url=thumb_url,
            open_url=open_url,
            service_links=service_links,
        ),
        path=prep.path,
        kind=choice.kind,
        source=source,
    )


async def _read_library_cover(ref: str) -> tuple[bytes | None, str | None]:
    async with session_scope() as s:
        track = await _find_track_readonly(s, ref)
        if track is None:
            return None, None
        if track.cover_key and (own := await covers_kept.track_cover(s, track.id)):
            return own, None
        album = await s.get(Album, track.album_id) if track.album_id is not None else None
        main_file = await main_of(s, track.id)
        track_path = main_file.path if main_file else None
        saved_cat = track.catalog if isinstance(track.catalog, dict) else {}
        fallback_url = saved_cat.get("cover_small_url") or saved_cat.get("cover_url")
        album_reldir_val = album_reldir(album) if album is not None else None

    if album_reldir_val is not None:
        cover_file = library_abs(album_reldir_val) / "cover.jpg"
        if await asyncio.to_thread(cover_file.is_file):
            try:
                raw = await asyncio.to_thread(cover_file.read_bytes)
                if raw:
                    return raw, None
            except OSError:
                log.debug("external thumb: unreadable album cover %s", cover_file)
    if track_path:
        audio_file = library_abs(track_path)
        if await asyncio.to_thread(audio_file.is_file):
            try:
                embedded = await asyncio.to_thread(tagger.read_cover, audio_file)
                if embedded:
                    return embedded, None
            except (tagger.UnsupportedFormat, MutagenError, OSError, ValueError):
                log.debug("external thumb: unreadable embedded cover in %s", track_path)
    return None, fallback_url if isinstance(fallback_url, str) else None


async def _resolve_external_cover_url(ref: str) -> str | None:
    if (hit := await remembered_track(ref)) is not None:
        if url := (hit.cover_small_url or hit.cover_url):
            return url
    try:
        src, _ = split_ref(ref)
    except ValueError:
        return None
    if src == "file":
        cand = await listen.file_candidate(ref)
        return cand.cover_url if cand is not None else None
    if src in STREAMING_CATALOGS:
        fetched = await catalog_track(ref)
        if fetched is not None:
            return fetched.cover_small_url or fetched.cover_url
    return None


async def resolve_thumb(raw_ref: str) -> bytes | None:
    """Resolve and encode a Telegram-ready JPEG thumbnail (`<= 320x320 px`, `<= 200 KB`) or return `None`."""
    ref = normalize_ref(raw_ref)
    raw, cover_url = await _read_library_cover(ref)
    if raw is None:
        target_url = cover_url or await _resolve_external_cover_url(ref)
        if target_url and covers.allowed(target_url):
            raw = await covers.fetch_cover(target_url, max_bytes=covers.MAX_BYTES)
    if not raw:
        return None
    return await asyncio.to_thread(telegram_thumbnail, raw)
