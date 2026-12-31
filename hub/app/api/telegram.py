"""«Отправить в Telegram»: pair an account and send library tracks, playlists, and albums through the shared bot."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import quotas, telegram, telegram_chats, telegram_deferred, telegram_share, telegram_share_log
from app.auth import current_user, invalidate_auth_cache
from app.db import get_session
from app.library.files import main_of
from app.lyrics import service as lyrics_service
from app.models.accounts import User
from app.models.integrations import TelegramGroup
from app.schema import Schema

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/telegram", tags=["telegram"])

MAX_COLLECTION_SEND_TRACKS = quotas.MAX_TG_SHARE_TRACKS
_prepare_audio = telegram_share.prepare_audio


class TelegramOut(Schema):
    configured: bool = False
    ready: bool = False  # the current user has started the bot using a personal link
    bot_username: str | None = None
    chat_name: str | None = None
    with_lyrics: bool = False  # «Отправить в Telegram» sends the track's text with it
    max_tracks: int = 10  # per-user limit (5..100) for tracks attached to a shared playlist or album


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
    queued: bool = False  # track was queued for priority download and will be delivered to Telegram automatically
    title: str
    version_label: str | None = None
    light: bool = False  # the light copy was sent (the file is over Telegram's limit)
    lyrics: bool = False  # the track's text went with it


class TelegramSendPlaylistIn(Schema):
    playlist_id: str = Field(min_length=1, max_length=64)
    track_ids: list[int] = Field(default_factory=list, max_length=MAX_COLLECTION_SEND_TRACKS)
    chat: int | None = None
    anonymous: bool = False


class TelegramSendAlbumIn(Schema):
    album_ref: str | None = Field(default=None, max_length=128)
    nd_album_id: str | None = Field(default=None, max_length=128)
    track_ids: list[int] = Field(default_factory=list, max_length=MAX_COLLECTION_SEND_TRACKS)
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
    return TelegramOut(
        configured=bot is not None,
        ready=linked is not None,
        bot_username=bot.username if bot else None,
        chat_name=linked.name if linked else None,
        with_lyrics=user.tg_with_lyrics,
        max_tracks=quotas.limits_for(user).tg_share_tracks,
    )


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
    changed = await telegram_chats.ensure_account_photo(bot, account, refresh=refresh)
    rows = await telegram_chats.groups(s, bot, account.telegram_id, refresh=refresh)
    if changed and not refresh:
        await s.commit()
    return [
        TelegramChatOut(
            id=0,
            kind="private",
            title=account.name or "Мне",
            photo=account.photo_key if account.photo else None,
        ),
        *[
            TelegramChatOut(id=c.id, kind=c.kind, title=c.title, photo=c.photo_key if c.photo else None)
            for c in rows
        ],
    ]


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


async def _deliver_collection(
    s: AsyncSession,
    user: User,
    bot: telegram.SharedBot,
    prepared: telegram_share.PreparedCollectionShare,
    *,
    chat: int | None,
    anonymous: bool,
) -> TelegramSentPlaylistOut:
    await s.commit()
    sender_id = await _linked_id(s, user, bot)
    target = sender_id if chat is None else (await _allowed_group(s, bot, chat, sender_id)).chat_id
    try:
        await telegram.send_playlist(
            bot.token,
            target,
            name=prepared.name,
            total_tracks=prepared.total_tracks,
            batches=prepared.batches,
            favorite_data=prepared.favorite_data,
            queue_data=prepared.queue_data,
            cover=prepared.cover,
            playlist_url=prepared.open_url,
            sender_id=None if anonymous else int(sender_id),
        )
    except telegram.TelegramError as e:
        raise HTTPException(502, str(e)) from e
    if prepared.shared_entries:
        try:
            await telegram_share_log.record_recent_shares(
                target_chat_id=target,
                sender_telegram_id=sender_id,
                sender_username=user.nd_username,
                anonymous=anonymous,
                entries=prepared.shared_entries,
            )
        except SQLAlchemyError as e:
            log.warning("telegram: could not record recent playlist share: %r", e)
    return TelegramSentPlaylistOut(name=prepared.name, tracks_sent=prepared.tracks_sent, light=prepared.any_light)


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


def _photo_response(photo: bytes | None) -> Response:
    if not photo:
        raise HTTPException(404, "У чата нет картинки")
    return Response(photo, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/chats/{chat}/photo", response_class=Response)
async def chat_photo(chat: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    if chat == 0:
        return _photo_response(await telegram_chats.account_photo(s, user.id))
    acct = await telegram_chats.linked_account(s, user.id)
    if (
        acct is not None
        and acct.telegram_id is not None
        and telegram_chats.has_cached_access(acct.bot_id, chat, acct.telegram_id)
    ):
        cached_row = await s.get(TelegramGroup, chat)
        if cached_row is not None and cached_row.bot_id == acct.bot_id:
            return _photo_response(cached_row.photo)
    bot = await _required_bot()
    telegram_id = await _linked_id(s, user, bot)
    row = await _allowed_group(s, bot, chat, telegram_id)
    return _photo_response(row.photo)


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
    invalidate_auth_cache(user_id=user.id)
    return await _out(s, u, await _bot())


@router.post("/send", response_model=TelegramSentOut)
async def send(body: TelegramSendIn, user: User = Depends(current_user),
               s: AsyncSession = Depends(get_session, scope="function")):
    bot = await _required_bot()
    sender_id = await _linked_id(s, user, bot)
    target = sender_id if body.chat is None else str((await _allowed_group(s, bot, body.chat, sender_id)).chat_id)
    want_lyrics = body.with_lyrics if body.with_lyrics is not None else user.tg_with_lyrics
    track = await lyrics_service.track_of(s, nd_song_id=body.nd_song_id, ref=body.ref)
    main_file = await main_of(s, track.id) if track is not None else None
    if track is None or main_file is None or not main_file.path:
        queued_title = await telegram_deferred.enqueue_deferred_track_send(
            s,
            user=user,
            track=track,
            raw_ref=body.ref,
            target_chat_id=target,
            sender_id=sender_id,
            anonymous=body.anonymous,
            want_lyrics=want_lyrics,
        )
        return TelegramSentOut(queued=True, title=queued_title)
    sent = await telegram_deferred.deliver_single_track(
        s,
        bot_token=bot.token,
        track=track,
        rel_path=main_file.path,
        target_chat_id=target,
        sender_id=sender_id,
        sender_username=user.nd_username,
        anonymous=body.anonymous,
        want_lyrics=want_lyrics,
    )
    return TelegramSentOut(title=sent.title, version_label=sent.version_label, light=sent.light, lyrics=sent.lyrics)


@router.post("/send-playlist", response_model=TelegramSentPlaylistOut)
async def send_playlist(body: TelegramSendPlaylistIn, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    bot = await _required_bot()
    await _linked_id(s, user, bot)
    prepared = await telegram_share.prepare_playlist_share(
        s,
        user,
        playlist_id=body.playlist_id,
        track_ids=body.track_ids,
    )
    return await _deliver_collection(s, user, bot, prepared, chat=body.chat, anonymous=body.anonymous)


@router.post("/send-album", response_model=TelegramSentPlaylistOut)
async def send_album(body: TelegramSendAlbumIn, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")):
    bot = await _required_bot()
    await _linked_id(s, user, bot)
    prepared = await telegram_share.prepare_album_share(
        s,
        user,
        album_ref=body.album_ref,
        nd_album_id=body.nd_album_id,
        track_ids=body.track_ids,
    )
    return await _deliver_collection(s, user, bot, prepared, chat=body.chat, anonymous=body.anonymous)
