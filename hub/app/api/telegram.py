"""«Отправить в Telegram»: pair an account and send library tracks through the shared bot."""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from mutagen import MutagenError
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import light, links, playlists, quotas, telegram, telegram_chats
from app.api.playlists import _collage_jpeg
from app.auth import current_user
from app.config import get_settings
from app.db import get_session
from app.errors import EXTERNAL_ERRORS
from app.jobs import download_requests
from app.jobs.queue import notify
from app.jobs.schemas import DownloadIn
from app.library import tagger
from app.library.versions import label_of
from app.lyrics import service as lyrics_service
from app.models.accounts import User
from app.models.integrations import TelegramGroup
from app.models.library import Track
from app.models.playlists import Playlist, PlaylistCover, PlaylistItem
from app.net import make_client
from app.schema import Schema

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/telegram", tags=["telegram"])

LIGHT_WAIT_S = 120  # a file over Telegram's limit or needing transcoding; making one takes a while
MAX_PLAYLIST_SEND_TRACKS = 5
MEDIA_GROUP_MAX_BYTES = 46 * 1024 * 1024  # keep total multipart upload safely under Telegram Bot API's 50 MB limit
PLAYLIST_COVER_PX = 600
PLAYLIST_COVER_MAX_BYTES = 20 * 1024 * 1024
# Telegram Bot API `sendAudio` only guarantees the music player widget for `.mp3` and AAC `.m4a`;
# `.opus`/`.ogg` (including `light.OPUS`) are turned into voice messages and `.flac`/`.webm` can degrade to documents.
TELEGRAM_AUDIO_SUFFIXES = frozenset({".mp3", ".m4a"})


async def _prepare_audio(src: Path, track_id: int) -> tuple[Path, bool]:
    """Return `(path, is_light)` guaranteed to be `.mp3` or AAC `.m4a` within Telegram's 50 MB bot limit."""
    stat = await asyncio.to_thread(src.stat)
    ident = f"lib:{track_id}:{stat.st_size}:{stat.st_mtime_ns}"
    oversize = stat.st_size > telegram.MAX_FILE_BYTES
    suffix = src.suffix.lower()
    needs_transcode = oversize or suffix not in TELEGRAM_AUDIO_SUFFIXES
    if not needs_transcode and suffix == ".m4a":
        codec = await light.codec(src, ident)
        if codec not in (None, "aac", "mp3"):
            needs_transcode = True
    if not needs_transcode:
        return src, False

    encodings = (light.AAC,) if oversize else (light.PLAYABLE, light.AAC)
    last_err: Exception | None = None
    for enc in encodings:
        try:
            copy = await asyncio.wait_for(light.convert(src, ident, enc), timeout=LIGHT_WAIT_S)
        except (RuntimeError, OSError, TimeoutError) as e:
            last_err = e
            log.warning("telegram: %s conversion of %s failed: %r", enc.name, src.name, e)
            continue
        if (await asyncio.to_thread(copy.stat)).st_size <= telegram.MAX_FILE_BYTES:
            return copy, oversize

    if oversize:
        raise HTTPException(413, "Файл больше 50 МБ — Telegram не принимает такие от ботов")
    raise HTTPException(502, "Не удалось подготовить аудиофайл для Telegram") from last_err


class TelegramOut(Schema):
    configured: bool = False
    ready: bool = False  # the current user has started the bot using a personal link
    bot_username: str | None = None
    chat_name: str | None = None
    with_lyrics: bool = False  # «Отправить в Telegram» sends the track's text with it


class TelegramLinkOut(TelegramOut):
    start_url: str | None = None


class TelegramPrefsIn(Schema):
    with_lyrics: bool


class TelegramChatOut(Schema):
    id: int
    kind: str  # private/group/supergroup/channel
    title: str
    photo: str | None = None  # the picture's key (it changes with the picture); None — the chat has none


class TelegramSendIn(Schema):
    nd_song_id: str | None = None
    ref: str | None = None
    chat: int | None = None  # one of the bot's chats (`/chats`); None: the private chat with the user
    with_lyrics: bool | None = None  # None: as the user's setting says
    anonymous: bool = False


class TelegramSentOut(Schema):
    ok: bool = True
    title: str
    version_label: str | None = None
    light: bool = False  # the light copy was sent (the file is over Telegram's limit)
    lyrics: bool = False  # the track's text went with it


class TelegramSendPlaylistIn(Schema):
    playlist_id: str = Field(min_length=1, max_length=64)
    track_ids: list[int] = Field(default_factory=list, max_length=MAX_PLAYLIST_SEND_TRACKS)
    chat: int | None = None
    anonymous: bool = False


class TelegramSentPlaylistOut(Schema):
    ok: bool = True
    name: str
    tracks_sent: int = 0
    light: bool = False


async def _bot() -> telegram.SharedBot | None:
    try:
        return await telegram.shared_bot()
    except telegram.TelegramError as exc:
        raise HTTPException(502, str(exc)) from exc


async def _required_bot() -> telegram.SharedBot:
    if (bot := await _bot()) is None:
        raise HTTPException(409, "Администратор Хаба ещё не настроил бота Telegram")
    return bot


async def _out(s: AsyncSession, user: User, bot: telegram.SharedBot | None) -> TelegramOut:
    linked = await telegram_chats.account(s, user.id, bot) if bot else None
    return TelegramOut(configured=bot is not None, ready=linked is not None, bot_username=bot.username if bot else None,
                       chat_name=linked.name if linked else None, with_lyrics=user.tg_with_lyrics)


async def _linked_id(s: AsyncSession, user: User, bot: telegram.SharedBot) -> str:
    account = await telegram_chats.account(s, user.id, bot)
    if account is None or account.telegram_id is None:
        raise HTTPException(409, "Откройте бота из HomeMusic и нажмите Start")
    return account.telegram_id


async def _chats_out(s: AsyncSession, user: User, *, refresh: bool = False) -> list[TelegramChatOut]:
    bot = await _bot()
    if bot and refresh:
        await _sync(bot)
    account = await telegram_chats.account(s, user.id, bot) if bot else None
    if bot is None or account is None or account.telegram_id is None:
        return []
    rows = await telegram_chats.groups(s, bot, account.telegram_id, refresh=refresh)
    return [TelegramChatOut(id=0, kind="private", title=account.name or "Мне"), *[
        TelegramChatOut(id=c.id, kind=c.kind, title=c.title, photo=c.photo_key if c.photo else None) for c in rows]]


async def _sync(bot: telegram.SharedBot) -> None:
    try:
        await telegram_chats.sync(bot)
    except telegram.TelegramError as exc:
        raise HTTPException(502, str(exc)) from exc


async def _allowed_group(s: AsyncSession, bot: telegram.SharedBot, chat: int, telegram_id: str) -> TelegramGroup:
    row = await s.get(TelegramGroup, chat)
    if row is not None:
        async with telegram.bot_of(bot.token, 10) as client:
            if await telegram_chats.can_send(client, bot, row, telegram_id):
                return row
    raise HTTPException(404, "Чат недоступен: проверьте своё членство и права бота")


@router.get("", response_model=TelegramOut)
async def status(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    return await _out(s, user, await _bot())


@router.post("/link", response_model=TelegramLinkOut)
async def link(response: Response, user: User = Depends(current_user),
               s: AsyncSession = Depends(get_session, scope="function")):
    """Issue a short-lived Start link for the authenticated Hub account."""
    bot = await _required_bot()
    url = await telegram_chats.link_url(s, user.id, bot)
    out = await _out(s, user, bot)
    await s.commit()
    response.headers["Cache-Control"] = "no-store"
    return TelegramLinkOut(**out.model_dump(), start_url=url)


@router.post("/check", response_model=TelegramOut)
async def check(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """Look for the chat again: the user has pressed Start in the bot."""
    bot = await _required_bot()
    await _sync(bot)
    return await _out(s, user, bot)


@router.get("/chats", response_model=list[TelegramChatOut])
async def chats(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    return await _chats_out(s, user)


@router.post("/chats/refresh", response_model=list[TelegramChatOut])
async def refresh_chats(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    rows = await _chats_out(s, user, refresh=True)
    await s.commit()
    return rows


@router.get("/chats/{chat}/photo", response_class=Response)
async def chat_photo(chat: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    bot = await _required_bot()
    telegram_id = await _linked_id(s, user, bot)
    row = await _allowed_group(s, bot, chat, telegram_id)
    if not row.photo:
        raise HTTPException(404, "У чата нет картинки")
    return Response(row.photo, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.delete("", response_model=TelegramOut)
async def disconnect(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    await telegram_chats.unlink(s, user.id)
    await s.commit()
    return await _out(s, user, await _bot())


@router.put("/prefs", response_model=TelegramOut)
async def prefs(body: TelegramPrefsIn, user: User = Depends(current_user),
                s: AsyncSession = Depends(get_session, scope="function")):
    u = await s.get(User, user.id)
    assert u is not None
    u.tg_with_lyrics = body.with_lyrics
    await s.commit()
    return await _out(s, u, await _bot())


@router.post("/send", response_model=TelegramSentOut)
async def send(body: TelegramSendIn, user: User = Depends(current_user),
               s: AsyncSession = Depends(get_session, scope="function")):
    bot = await _required_bot()
    await _linked_id(s, user, bot)
    track = await lyrics_service.track_of(s, nd_song_id=body.nd_song_id, ref=body.ref)
    # When an undownloaded catalog track is shared to Telegram, boost a priority download automatically instead of failing idle.
    if track is None or not track.path:
        dl_ref = ((track.ref if track else None) or body.ref or "").strip()
        if dl_ref and dl_ref.partition(":")[0] in {"dz", "ym", "sp", "am", "hm"}:
            await quotas.check_download_quota(s, user)
            await download_requests.create_batch(s, user, DownloadIn(track_refs=[dl_ref]), origin="catalog")
            await s.commit()
            notify()
            raise HTTPException(
                409,
                "Трек поставлен в приоритетную загрузку — повторите отправку через несколько секунд, когда скачивание завершится",
            )
        raise HTTPException(404, "Трек ещё не скачан на сервер — отправить его можно, когда загрузка закончится")
    src = get_settings().library_dir / track.path
    if not src.is_file():
        raise HTTPException(404, "Файл трека не найден в библиотеке")
    path, is_light = await _prepare_audio(src, track.id)
    try:
        cover = await asyncio.to_thread(tagger.read_cover, src)
    except (tagger.UnsupportedFormat, MutagenError, OSError, ValueError) as e:  # a file the tagger cannot read is still sent, without the picture
        log.info("telegram: no cover of %s: %r", track.path, e)
        cover = None
    text = ""
    if body.with_lyrics if body.with_lyrics is not None else user.tg_with_lyrics:
        try:
            text = lyrics_service.text_of(await lyrics_service.ensure(s, track))
            await s.commit()
        except (*EXTERNAL_ERRORS, SQLAlchemyError, ValueError) as e:  # the track goes without its text rather than not at all
            log.info("telegram: no lyrics of %s: %r", track.path, e)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", f"{track.artist} - {track.title}").strip()[:120] or "track"
    service_links: list[tuple[str, str]] = []
    try:
        resolved = await links.of_track(s, track)
        await s.commit()
        if hm_url := resolved.get("homemusic"):
            service_links.append(("HomeMusic", str(hm_url)))
        service_links.extend(
            (str(item["title"]), str(item["url"]))
            for item in (resolved.get("links") or [])
            if item.get("service") in {"spotify", "yandex", "ytm", "deezer", "youtube", "soundcloud"}
            and item.get("title") and item.get("url")
        )
    except (*EXTERNAL_ERRORS, SQLAlchemyError, ValueError) as e:  # the track goes without links rather than not at all
        log.info("telegram: no links of %s: %r", track.path, e)

    version_label = await label_of(s, track.id)
    display_title = f"{track.title} ({version_label})" if version_label else track.title
    # Re-read the pairing and verify group membership just before uploading.
    await s.commit()
    sender_id = await _linked_id(s, user, bot)
    target = sender_id if body.chat is None else (await _allowed_group(s, bot, body.chat, sender_id)).chat_id
    try:
        await telegram.send_audio(bot.token, target, path, filename=f"{name}{path.suffix.lower()}",
                                  title=display_title, performer=track.artist, duration_s=track.duration_s, cover=cover,
                                  lyrics=text, service_links=service_links,
                                  favorite_data=telegram_chats.track_button_data(track, "like"),
                                  queue_data=telegram_chats.track_button_data(track, "queue"),
                                  sender_id=None if body.anonymous else int(sender_id))
    except telegram.TelegramError as e:
        raise HTTPException(502, str(e)) from e
    return TelegramSentOut(title=track.title, version_label=version_label, light=is_light, lyrics=bool(text))


async def _playlist_cover_bytes(s: AsyncSession, playlist_id: int) -> bytes | None:
    """Resolve a playlist cover for Telegram: user's own JPEG first, else a 2x2 collage of its tracks' covers."""
    own = await s.get(PlaylistCover, playlist_id)
    if own is not None and own.image:
        return own.image

    raws: list[bytes] = []
    lib_dir = get_settings().library_dir
    rows = list((await s.scalars(
        select(Track.path).join(PlaylistItem, PlaylistItem.track_id == Track.id)
        .where(PlaylistItem.playlist_id == playlist_id, Track.path.is_not(None))
        .order_by(PlaylistItem.position, PlaylistItem.id)
        .limit(16)
    )).all())
    seen_hashes: set[int] = set()
    for rel in rows:
        if len(raws) >= 4:
            break
        src = lib_dir / rel
        if not src.is_file():
            continue
        try:
            cov = await asyncio.to_thread(tagger.read_cover, src)
        except (tagger.UnsupportedFormat, MutagenError, OSError, ValueError):
            continue
        if cov and (h := hash(cov)) not in seen_hashes:
            seen_hashes.add(h)
            raws.append(cov)

    if len(raws) < 4:
        urls = await playlists.collage_cover_urls(s, playlist_id, limit=4)
        if urls:
            async def fetch_one(client, url: str) -> bytes | None:
                try:
                    r = await client.get(url)
                    r.raise_for_status()
                    return r.content if len(r.content) <= PLAYLIST_COVER_MAX_BYTES else None
                except (*EXTERNAL_ERRORS, ValueError):
                    return None

            async with make_client(timeout=10) as client:
                got = await asyncio.gather(*(fetch_one(client, u) for u in urls))
            for b in got:
                if b and len(raws) < 4 and (h := hash(b)) not in seen_hashes:
                    seen_hashes.add(h)
                    raws.append(b)

    if not raws:
        return None
    try:
        return await asyncio.to_thread(_collage_jpeg, raws[:4], PLAYLIST_COVER_PX)
    except (ValueError, OSError) as e:
        log.info("telegram: playlist %s collage failed: %r", playlist_id, e)
        return None


async def _force_aac(src: Path, track_id: int) -> Path | None:
    stat = await asyncio.to_thread(src.stat)
    ident = f"lib:{track_id}:{stat.st_size}:{stat.st_mtime_ns}"
    try:
        return await asyncio.wait_for(light.convert(src, ident, light.AAC), timeout=LIGHT_WAIT_S)
    except (RuntimeError, OSError, TimeoutError) as e:
        log.warning("telegram: AAC compression of %s failed: %r", src.name, e)
        return None


@router.post("/send-playlist", response_model=TelegramSentPlaylistOut)
async def send_playlist(body: TelegramSendPlaylistIn, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    bot = await _required_bot()
    await _linked_id(s, user, bot)
    if not body.playlist_id.isdigit():
        raise HTTPException(404, "Плейлист не найден")
    p = await s.get(Playlist, int(body.playlist_id))
    if p is None or p.kind != "user" or (p.user_id != user.id and not p.is_public):
        raise HTTPException(404, "Плейлист не найден")

    total_tracks = int(await s.scalar(select(func.count(PlaylistItem.id)).where(PlaylistItem.playlist_id == p.id)) or 0)
    unique_ids = list(dict.fromkeys(body.track_ids))
    if len(unique_ids) > MAX_PLAYLIST_SEND_TRACKS:
        raise HTTPException(400, f"Можно прикрепить не больше {MAX_PLAYLIST_SEND_TRACKS} треков")

    prepared: list[tuple[Track, Path, Path, int, bool]] = []
    any_light = False
    if unique_ids:
        rows = list((await s.scalars(
            select(Track).join(PlaylistItem, PlaylistItem.track_id == Track.id)
            .where(PlaylistItem.playlist_id == p.id, PlaylistItem.track_id.in_(unique_ids))
        )).all())
        by_id = {t.id: t for t in rows}
        lib_dir = get_settings().library_dir
        for tid in unique_ids:
            track = by_id.get(tid)
            if track is None:
                raise HTTPException(404, "Один из выбранных треков не найден в этом плейлисте")
            if not track.path:
                raise HTTPException(400, f"Трек «{track.title}» ещё не скачан на сервер")
            src = lib_dir / track.path
            if not src.is_file():
                raise HTTPException(404, f"Файл трека «{track.title}» не найден в библиотеке")
            path, is_light = await _prepare_audio(src, track.id)
            size = (await asyncio.to_thread(path.stat)).st_size
            prepared.append((track, src, path, size, is_light))
            any_light = any_light or is_light

        # Telegram Bot API enforces a 50 MB limit on the entire multipart upload of `sendMediaGroup`.
        if len(prepared) >= 2 and sum(x[3] for x in prepared) > MEDIA_GROUP_MAX_BYTES:
            order = sorted(range(len(prepared)), key=lambda i: prepared[i][3], reverse=True)
            for idx in order:
                if sum(x[3] for x in prepared) <= MEDIA_GROUP_MAX_BYTES:
                    break
                track, src, path, size, is_light = prepared[idx]
                aac = await _force_aac(src, track.id)
                if aac is not None:
                    new_size = (await asyncio.to_thread(aac.stat)).st_size
                    if new_size < size:
                        prepared[idx] = (track, src, aac, new_size, True)
                        any_light = True
            if sum(x[3] for x in prepared) > telegram.MAX_FILE_BYTES:
                raise HTTPException(413, "Выбранные треки вместе больше 50 МБ — выберите меньше треков")

    audio_items: list[telegram.PlaylistAudioItem] = []
    for track, src, path, _, _ in prepared:
        try:
            cov = await asyncio.to_thread(tagger.read_cover, src)
        except (tagger.UnsupportedFormat, MutagenError, OSError, ValueError):
            cov = None
        version_label = await label_of(s, track.id)
        display_title = f"{track.title} ({version_label})" if version_label else track.title
        fname = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", f"{track.artist} - {track.title}").strip()[:120] or "track"
        audio_items.append(telegram.PlaylistAudioItem(
            path=path,
            filename=f"{fname}{path.suffix.lower()}",
            title=display_title,
            performer=track.artist,
            duration_s=track.duration_s,
            cover=cov,
        ))

    cover_bytes = await _playlist_cover_bytes(s, p.id) if not audio_items else None
    playlist_url = links.playlist_open_url(p.id)
    favorite_data = telegram_chats.playlist_button_data(p, "like")
    queue_data = telegram_chats.playlist_button_data(p, "queue")

    await s.commit()
    sender_id = await _linked_id(s, user, bot)
    target = sender_id if body.chat is None else (await _allowed_group(s, bot, body.chat, sender_id)).chat_id
    try:
        await telegram.send_playlist(
            bot.token,
            target,
            name=p.name,
            total_tracks=total_tracks,
            items=audio_items,
            favorite_data=favorite_data,
            queue_data=queue_data,
            cover=cover_bytes,
            playlist_url=playlist_url,
            sender_id=None if body.anonymous else int(sender_id),
        )
    except telegram.TelegramError as e:
        raise HTTPException(502, str(e)) from e
    return TelegramSentPlaylistOut(name=p.name, tracks_sent=len(audio_items), light=any_light)
