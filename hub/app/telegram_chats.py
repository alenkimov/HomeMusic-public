"""Account pairing, group membership and personal favorites for the shared bot."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import logging
import re
import secrets
import time
from datetime import timedelta
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Update
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app import account_security, favorites, favorites_liked, playback_queue, telegram
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.models.accounts import AuthChallenge, User
from app.models.base import utcnow
from app.models.integrations import TelegramAccount, TelegramGroup
from app.models.library import Track
from app.models.playlists import Playlist, PlaylistItem, SavedPlaylist
from app.play_events import FavoriteTarget

log = logging.getLogger(__name__)
GROUP_KINDS = ("group", "supergroup", "channel")
POLL_S = 25
_LINK_TTL = timedelta(minutes=15)
_LINK = re.compile(r"hm_[A-Za-z0-9_-]{32}")
_LOGIN = re.compile(r"login_[A-Za-z0-9_-]{32}")
_AUTH_BUTTON = re.compile(r"(tg_auth_ok|tg_auth_no):([a-f0-9]{24}):([a-f0-9]{16})")
_TRACK_BUTTON = re.compile(r"(like|queue):([1-9][0-9]{0,18}):[a-f0-9]{32}")
_PLAYLIST_BUTTON = re.compile(r"(pl_like|pl_queue):([1-9][0-9]{0,18}):[a-f0-9]{32}")
_TG_ERRORS = (TelegramAPIError, TimeoutError, OSError)
_offsets: dict[str, int] = {}
_poll_lock = asyncio.Lock()
_ACCESS_TTL_S = 600.0
_ACCESS_CACHE_CAP = 4096
_group_access: dict[tuple[str, int, str], float] = {}


def remember_access(bot_id: str, group_id: int, telegram_id: str) -> None:
    """Cache confirmed group send/read access for `(bot_id, group_id, telegram_id)`."""
    now = time.monotonic()
    key = (bot_id, group_id, telegram_id)
    if key not in _group_access and len(_group_access) >= _ACCESS_CACHE_CAP:
        for expired_key in [k for k, exp in _group_access.items() if exp <= now]:
            _group_access.pop(expired_key, None)
        if len(_group_access) >= _ACCESS_CACHE_CAP:
            _group_access.clear()
    _group_access[key] = now + _ACCESS_TTL_S


def has_cached_access(bot_id: str, group_id: int, telegram_id: str) -> bool:
    key = (bot_id, group_id, telegram_id)
    exp = _group_access.get(key)
    if exp is None:
        return False
    if exp <= time.monotonic():
        _group_access.pop(key, None)
        return False
    return True


def clear_access_cache(telegram_id: str | None = None) -> None:
    if telegram_id is None:
        _group_access.clear()
        return
    for key in [k for k in _group_access if k[2] == telegram_id]:
        _group_access.pop(key, None)


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


async def linked_account(s: AsyncSession, user_id: int) -> TelegramAccount | None:
    return await s.scalar(
        select(TelegramAccount).where(
            TelegramAccount.user_id == user_id,
            TelegramAccount.telegram_id.is_not(None),
        ).execution_options(populate_existing=True)
    )


async def account_photo(s: AsyncSession, user_id: int) -> bytes | None:
    return await s.scalar(
        select(TelegramAccount.photo).where(
            TelegramAccount.user_id == user_id,
            TelegramAccount.telegram_id.is_not(None),
        ).execution_options(populate_existing=True)
    )


async def account(s: AsyncSession, user_id: int, bot: telegram.SharedBot) -> TelegramAccount | None:
    return await s.scalar(select(TelegramAccount).where(
        TelegramAccount.user_id == user_id, TelegramAccount.bot_id == bot.id, TelegramAccount.telegram_id.is_not(None)
    ).execution_options(populate_existing=True))


async def link_url(s: AsyncSession, user_id: int, bot: telegram.SharedBot) -> str | None:
    code = "hm_" + secrets.token_urlsafe(24)
    attrs = dict(
        bot_id=bot.id,
        telegram_id=None,
        name=None,
        link_digest=_digest(code),
        link_expires_at=utcnow() + _LINK_TTL,
        photo=None,
        photo_key=None,
        photo_checked_at=None,
    )
    stmt = insert(TelegramAccount).values(user_id=user_id, **attrs).on_conflict_do_update(
        index_elements=[TelegramAccount.user_id], set_=attrs,
        where=(TelegramAccount.bot_id != bot.id) | TelegramAccount.telegram_id.is_(None),
    ).returning(TelegramAccount.user_id)
    if await s.scalar(stmt) is None:
        return None
    return f"https://t.me/{bot.username}?start={code}"


async def unlink(s: AsyncSession, user_id: int) -> None:
    tg_id = await s.scalar(
        delete(TelegramAccount).where(TelegramAccount.user_id == user_id).returning(TelegramAccount.telegram_id)
    )
    if tg_id:
        clear_access_cache(tg_id)


def _plain(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def _status(member: Any) -> str:
    return _plain(member.status)


def _can_post(member: Any, kind: str) -> bool:
    return _status(member) == "creator" or (
        _status(member) == "administrator" and (kind != "channel" or bool(member.can_post_messages)))


def _lookup(bot: telegram.SharedBot, chat_id: int | str):
    return (TelegramGroup.bot_id == bot.id, TelegramGroup.chat_id == str(chat_id))


async def _chat_details(bot: Bot, chat_id: str, previous: str | None = None) -> dict:
    try:
        full = await bot.get_chat(chat_id=int(chat_id))
    except _TG_ERRORS:
        return {}
    fields: dict[str, Any] = {"title": full.title[:256]} if full.title else {}
    if full.photo is None:
        fields.update(photo=None, photo_key=None)
    elif full.photo.small_file_unique_id != previous:
        try:
            buf = io.BytesIO()
            await bot.download(full.photo.small_file_id, destination=buf)
            fields.update(photo=buf.getvalue(), photo_key=full.photo.small_file_unique_id[:64])
        except _TG_ERRORS as e:
            log.debug("telegram_chats: avatar download failed for chat %s: %r", chat_id, e)
    return fields


async def _save_group(s: AsyncSession, shared: telegram.SharedBot, bot: Bot, chat: Any) -> None:
    existing = await s.scalar(select(TelegramGroup).where(*_lookup(shared, chat.id)))
    attrs = {"kind": _plain(chat.type), "title": (chat.title or str(chat.id))[:256]}
    # A transient Telegram error leaves the last known picture in place.
    attrs.update(await _chat_details(bot, str(chat.id), existing.photo_key if existing else None))
    stmt = insert(TelegramGroup).values(bot_id=shared.id, chat_id=str(chat.id), **attrs)
    await s.execute(stmt.on_conflict_do_update(index_elements=["bot_id", "chat_id"], set_=attrs))


async def can_send(bot: Bot, shared: telegram.SharedBot, group: TelegramGroup, telegram_id: str) -> bool:
    if group.bot_id != shared.id or group.kind not in GROUP_KINDS:
        return False
    try:
        bot_member = await bot.get_chat_member(chat_id=int(group.chat_id), user_id=int(shared.id))
        if not _can_post(bot_member, group.kind):
            _group_access.pop((shared.id, group.id, telegram_id), None)
            return False
        member = await bot.get_chat_member(chat_id=int(group.chat_id), user_id=int(telegram_id))
    except (TelegramBadRequest, TelegramForbiddenError):
        _group_access.pop((shared.id, group.id, telegram_id), None)
        return False
    except _TG_ERRORS:
        return False  # Telegram did not confirm membership
    if group.kind == "channel":
        allowed = _can_post(member, "channel")
    else:
        allowed = _status(member) in ("creator", "administrator", "member") or (
            _status(member) == "restricted" and bool(member.is_member) and bool(member.can_send_audios))
    if allowed:
        remember_access(shared.id, group.id, telegram_id)
    else:
        _group_access.pop((shared.id, group.id, telegram_id), None)
    return allowed


async def _download_tg_photo(bot: Bot, file_id: str) -> bytes:
    buf = io.BytesIO()
    await bot.download(file_id, destination=buf)
    return buf.getvalue()


async def _fetch_account_photo(bot: Bot, account: TelegramAccount) -> bool:
    if account.telegram_id is None:
        return False
    user_id = int(account.telegram_id)
    try:
        photos = await bot.get_user_profile_photos(user_id=user_id, limit=1)
        photo_rows = photos.photos if photos and photos.photos else []
        if photo_rows and photo_rows[0]:
            sizes = photo_rows[0]
            chosen = sizes[1] if len(sizes) > 1 else sizes[0]
            key = str(chosen.file_unique_id)[:64]
            if key != account.photo_key or account.photo is None:
                account.photo = await _download_tg_photo(bot, chosen.file_id)
                account.photo_key = key
        else:
            full = await bot.get_chat(chat_id=user_id)
            if full.photo is not None:
                key = str(full.photo.small_file_unique_id)[:64]
                if key != account.photo_key or account.photo is None:
                    account.photo = await _download_tg_photo(bot, full.photo.small_file_id)
                    account.photo_key = key
            else:
                account.photo = None
                account.photo_key = None
    except (telegram.TelegramError, *_TG_ERRORS) as e:
        log.debug("telegram_chats: avatar download failed for user %s: %r", account.user_id, e)
        return False
    account.photo_checked_at = utcnow()
    return True


async def ensure_account_photo(
    shared: telegram.SharedBot,
    account: TelegramAccount,
    *,
    refresh: bool = False,
) -> bool:
    """Fetch and cache the linked user's Telegram profile photo (at most once every 24h unless `refresh`)."""
    if account.telegram_id is None:
        return False
    if (
        not refresh
        and account.photo_checked_at is not None
        and (utcnow() - account.photo_checked_at) < timedelta(hours=24)
    ):
        return False
    try:
        async with telegram.bot_of(shared.token, 10) as bot:
            return await _fetch_account_photo(bot, account)
    except (telegram.TelegramError, *_TG_ERRORS) as e:
        log.debug("telegram_chats: avatar download failed for user %s: %r", account.user_id, e)
        return False


async def sync_linked_account_photos(shared: telegram.SharedBot, *, bot: Bot | None = None) -> int:
    """Refresh Telegram profile photos for linked accounts due for a 24h sync."""
    cutoff = utcnow() - timedelta(hours=24)
    async with session_scope() as s:
        due = list((await s.scalars(
            select(TelegramAccount).where(
                TelegramAccount.bot_id == shared.id,
                TelegramAccount.telegram_id.is_not(None),
                TelegramAccount.photo_checked_at.is_(None) | (TelegramAccount.photo_checked_at <= cutoff),
            )
        )).all())
        if not due:
            return 0
        updated = 0
        if bot is not None:
            for acct in due:
                if await _fetch_account_photo(bot, acct):
                    updated += 1
        else:
            async with telegram.bot_of(shared.token, 15) as open_bot:
                for acct in due:
                    if await _fetch_account_photo(open_bot, acct):
                        updated += 1
        return updated


async def groups(s: AsyncSession, shared: telegram.SharedBot, telegram_id: str, *, refresh: bool = False) -> list[TelegramGroup]:
    if refresh:
        clear_access_cache(telegram_id)
    rows = list((await s.scalars(select(TelegramGroup).where(TelegramGroup.bot_id == shared.id))).all())
    if not rows:
        return []
    limit = asyncio.Semaphore(8)
    async with telegram.bot_of(shared.token, 10) as bot:
        async def visible(row: TelegramGroup) -> bool:
            async with limit:
                if not await can_send(bot, shared, row, telegram_id):
                    return False
                if refresh:
                    for key, value in (await _chat_details(bot, row.chat_id, row.photo_key)).items():
                        setattr(row, key, value)
                return True

        allowed = await asyncio.gather(*(visible(row) for row in rows))
    return sorted((row for row, yes in zip(rows, allowed, strict=True) if yes), key=lambda row: row.title.casefold())


async def _handle_login_start(
    s: AsyncSession,
    shared: telegram.SharedBot,
    tg_id: str,
    code: str,
) -> tuple[str, InlineKeyboardMarkup | None]:
    user = await s.scalar(
        select(User)
        .join(TelegramAccount, TelegramAccount.user_id == User.id)
        .where(TelegramAccount.bot_id == shared.id, TelegramAccount.telegram_id == tg_id)
    )
    if user is None:
        return (
            "Этот Telegram ещё не привязан к аккаунту HomeMusic. "
            "Сначала войдите по логину и паролю и подключите Telegram в разделе Настройки → Безопасность.",
            None,
        )
    chal = await s.scalar(
        select(AuthChallenge)
        .where(
            AuthChallenge.id == _digest(code),
            AuthChallenge.kind == "tg_login",
            AuthChallenge.expires_at > utcnow(),
        )
        .with_for_update()
    )
    if chal is None or str((chal.payload or {}).get("status") or "") != "pending":
        return "Ссылка для входа устарела. Нажмите «Войти через Telegram» в HomeMusic ещё раз.", None
    if chal.user_id is not None and chal.user_id != user.id:
        return "Эта ссылка уже открыта другим аккаунтом. Запросите новую ссылку в HomeMusic.", None
    chal.user_id = user.id
    device = str((chal.payload or {}).get("device") or "Браузер")
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Подтвердить вход",
                    callback_data=account_security.tg_auth_button_data(chal.id, True),
                ),
                InlineKeyboardButton(
                    text="❌ Отклонить",
                    callback_data=account_security.tg_auth_button_data(chal.id, False),
                ),
            ]
        ]
    )
    text = (
        f"Вход в HomeMusic\n"
        f"Аккаунт: {user.nd_username}\n"
        f"Устройство: {device}\n\n"
        "Подтвердите вход, только если это вы только что нажали кнопку на экране входа."
    )
    return text, markup


async def _private(
    s: AsyncSession,
    shared: telegram.SharedBot,
    msg: Any,
) -> tuple[str, InlineKeyboardMarkup | None] | None:
    sender = msg.from_user
    if sender is None or sender.is_bot or sender.id != msg.chat.id:
        return None
    text = (msg.text or "").split(maxsplit=1)
    is_start = bool(text and text[0].lower() in ("/start", f"/start@{shared.username.lower()}"))
    tg_id = str(sender.id)
    if is_start and len(text) == 2 and _LOGIN.fullmatch(text[1].strip()):
        return await _handle_login_start(s, shared, tg_id, text[1].strip())
    existing = aliased(TelegramAccount)
    occupied = select(existing.user_id).where(existing.bot_id == shared.id, existing.telegram_id == tg_id).exists()
    if is_start and len(text) == 2 and _LINK.fullmatch(text[1].strip()):
        stmt = (update(TelegramAccount)
                .where(TelegramAccount.bot_id == shared.id,
                       TelegramAccount.link_digest == _digest(text[1].strip()),
                       TelegramAccount.link_expires_at > utcnow(), TelegramAccount.telegram_id.is_(None), ~occupied)
                .values(telegram_id=tg_id, name=telegram.chat_name(msg.chat)[:128], link_digest=None, link_expires_at=None)
                .returning(TelegramAccount.user_id))
        if await s.scalar(stmt) is not None:
            return "Telegram подключён. Теперь в HomeMusic можно отправлять треки в этот чат.", None
        if await s.scalar(select(existing.user_id).where(existing.bot_id == shared.id, existing.telegram_id == tg_id)):
            return "Этот Telegram уже подключён к HomeMusic.", None
        return "Ссылка для подключения устарела. Откройте новую в HomeMusic → Меню → Telegram.", None
    linked = await s.scalar(select(existing.user_id).where(existing.bot_id == shared.id, existing.telegram_id == tg_id))
    if linked:
        return ("Telegram уже подключён. Отправляйте треки через «Поделиться» в HomeMusic.", None) if is_start else None
    return "Чтобы получать треки, откройте HomeMusic → Меню → Telegram и нажмите «Открыть бота».", None


async def _apply(
    s: AsyncSession,
    shared: telegram.SharedBot,
    bot: Bot,
    item: Update,
) -> tuple[int, str, InlineKeyboardMarkup | None] | None:
    if event := item.my_chat_member:
        kind = _plain(event.chat.type)
        if kind in GROUP_KINDS:
            if _can_post(event.new_chat_member, kind):
                await _save_group(s, shared, bot, event.chat)
            else:
                await s.execute(delete(TelegramGroup).where(*_lookup(shared, event.chat.id)))
        return None
    if (msg := item.message) is None:
        return None
    kind = _plain(msg.chat.type)
    if kind == "private":
        reply = await _private(s, shared, msg)
        return (msg.chat.id, reply[0], reply[1]) if reply else None
    if msg.migrate_to_chat_id:
        row = await s.scalar(select(TelegramGroup).where(*_lookup(shared, msg.chat.id)))
        if row is not None:
            stmt = insert(TelegramGroup).values(bot_id=shared.id, chat_id=str(msg.migrate_to_chat_id),
                                                kind="supergroup", title=row.title, photo=row.photo, photo_key=row.photo_key)
            await s.execute(stmt.on_conflict_do_nothing(index_elements=["bot_id", "chat_id"]))
            await s.delete(row)
        return None
    # Discover a group that had already made the bot an admin before HomeMusic started polling it.
    command = (msg.text or "").lower().split(maxsplit=1)
    if kind in ("group", "supergroup") and command and command[0] in ("/homemusic", f"/homemusic@{shared.username.lower()}"):
        try:
            member = await bot.get_chat_member(chat_id=msg.chat.id, user_id=int(shared.id))
        except _TG_ERRORS:
            return None
        if _can_post(member, kind):
            await _save_group(s, shared, bot, msg.chat)
    return None


async def _reply(bot: Bot, chat_id: int, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    if markup is None:
        url = get_settings().public_hub_url.rstrip("/")
        if url.startswith(("http://", "https://")):
            markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Открыть HomeMusic", url=url + "/#/more")]])
    try:
        await bot.send_message(chat_id=chat_id, text=text, reply_markup=markup)
    except _TG_ERRORS:
        log.info("telegram: could not reply to a private message")


def track_button_data(track: Track, action: str) -> str:
    key = f"{action}:{track.id}"
    # Bind the button to this recording even after a database restore.
    message = f"telegram:{key}:{track.created_at.isoformat()}"
    signature = hmac.digest(get_settings().hub_secret_key.encode("ascii"), message.encode("ascii"), "sha256")
    return f"{key}:{signature[:16].hex()}"


def playlist_button_data(playlist: Playlist, action: str) -> str:
    key = f"pl_{action}:{playlist.id}"
    message = f"telegram:{key}:{playlist.created_at.isoformat()}"
    signature = hmac.digest(get_settings().hub_secret_key.encode("ascii"), message.encode("ascii"), "sha256")
    return f"{key}:{signature[:16].hex()}"


async def _playlist_action(s: AsyncSession, shared: telegram.SharedBot, query: CallbackQuery) -> tuple[int | None, str]:
    data = query.data or ""
    match = _PLAYLIST_BUTTON.fullmatch(data)
    if not match or query.from_user.is_bot or int(match[2]) > 2**63 - 1:
        return None, "Кнопка недоступна"
    user = await s.scalar(select(User).join(TelegramAccount, TelegramAccount.user_id == User.id).where(
        TelegramAccount.bot_id == shared.id, TelegramAccount.telegram_id == str(query.from_user.id)))
    if user is None:
        return None, "Подключите Telegram в HomeMusic → Меню → Telegram бот"
    action, ident = match.groups()
    playlist = await s.get(Playlist, int(ident))
    raw_action = action.removeprefix("pl_")
    if playlist is None or not hmac.compare_digest(data, playlist_button_data(playlist, raw_action)):
        return None, "Этот плейлист недоступен"
    if playlist.kind != "user" or (playlist.user_id != user.id and not playlist.is_public):
        return None, "Плейлист скрыт владельцем"

    if raw_action == "queue":
        rows = list((await s.scalars(
            select(Track).join(PlaylistItem, PlaylistItem.track_id == Track.id)
            .where(PlaylistItem.playlist_id == playlist.id, Track.path.is_not(None))
            .order_by(PlaylistItem.position, PlaylistItem.id)
        )).all())
        if not rows:
            return None, "В плейлисте нет скачанных треков"
        count = await playback_queue.append(
            s, user.id, [playback_queue.from_track(t) for t in rows],
            source_key=f"tg:{_digest(query.id)[:48]}",
        )
        return (user.id if count else None), (f"Добавлено в очередь: {count}" if count else "Уже добавлено в очередь")

    if playlist.user_id == user.id:
        return None, "Это ваш плейлист"
    exists = await s.scalar(select(SavedPlaylist.playlist_id).where(
        SavedPlaylist.user_id == user.id, SavedPlaylist.playlist_id == playlist.id))
    if exists is not None:
        return None, "Плейлист уже в вашей медиатеке"
    await s.execute(insert(SavedPlaylist).values(user_id=user.id, playlist_id=playlist.id).on_conflict_do_nothing())
    return user.id, "Плейлист сохранён в медиатеку"


async def _track_action(s: AsyncSession, shared: telegram.SharedBot, query: CallbackQuery) -> tuple[int | None, str]:
    data = query.data or ""
    match = _TRACK_BUTTON.fullmatch(data)
    if not match or query.from_user.is_bot or int(match[2]) > 2**63 - 1:
        return None, "Кнопка недоступна"
    user = await s.scalar(select(User).join(TelegramAccount, TelegramAccount.user_id == User.id).where(
        TelegramAccount.bot_id == shared.id, TelegramAccount.telegram_id == str(query.from_user.id)))
    if user is None:
        return None, "Подключите Telegram в HomeMusic → Меню → Telegram бот"
    action, ident = match.groups()
    track = await s.get(Track, int(ident))
    if track is None or not hmac.compare_digest(data, track_button_data(track, action)):
        return None, "Этот трек недоступен"

    if action == "queue":
        count = await playback_queue.append(s, user.id, [playback_queue.from_track(track)],
                                            source_key=f"tg:{_digest(query.id)[:48]}")
        return (user.id if count else None), ("Добавлено в очередь" if count else "Уже добавлено в очередь")

    liked = select(PlaylistItem.id).join(Playlist).where(
        Playlist.user_id == user.id, Playlist.kind == "liked", PlaylistItem.track_id == track.id)
    if await s.scalar(select(liked.exists())):
        return None, "Уже в Любимом"
    await favorites.command(s, user, [FavoriteTarget(track_id=track.id)], liked=True,
                            operation=f"tg:{query.id}", client="telegram")
    await favorites_liked.project_liked(s, user.id)
    return user.id, "Добавлено в Любимое"


async def _auth_action(s: AsyncSession, shared: telegram.SharedBot, query: CallbackQuery) -> tuple[str, str | None]:
    data = query.data or ""
    match = _AUTH_BUTTON.fullmatch(data)
    if not match or query.from_user.is_bot:
        return "Кнопка недоступна", None
    user = await s.scalar(
        select(User)
        .join(TelegramAccount, TelegramAccount.user_id == User.id)
        .where(TelegramAccount.bot_id == shared.id, TelegramAccount.telegram_id == str(query.from_user.id))
    )
    if user is None:
        return "Подключите Telegram в HomeMusic → Настройки → Безопасность", None
    action, short_id, _ = match.groups()
    approve = action == "tg_auth_ok"
    chal = await s.scalar(
        select(AuthChallenge)
        .where(
            AuthChallenge.kind == "tg_login",
            AuthChallenge.id.like(f"{short_id}%"),
            AuthChallenge.user_id == user.id,
            AuthChallenge.expires_at > utcnow(),
        )
        .with_for_update()
    )
    if chal is None or not account_security.verify_tg_auth_button_data(data, chal.id, approve):
        return "Запрос на вход устарел", None
    if str((chal.payload or {}).get("status") or "") != "pending":
        return "Этот запрос уже обработан", None
    chal.payload = {**(chal.payload or {}), "status": "approved" if approve else "rejected"}
    msg = (
        f"✅ Вход в HomeMusic ({user.nd_username}) подтверждён. Вернитесь в приложение."
        if approve
        else "❌ Запрос на вход отклонён."
    )
    return msg, msg


async def _answer_auth_button(shared: telegram.SharedBot, bot: Bot, query: CallbackQuery) -> None:
    edited: str | None = None
    try:
        async with session_scope() as s:
            answer, edited = await _auth_action(s, shared, query)
    except (*EXTERNAL_ERRORS, SQLAlchemyError, ValueError) as exc:
        log.warning("telegram: auth button failed: %s", type(exc).__name__)
        answer = "Не удалось обработать вход. Попробуйте ещё раз"
    try:
        await bot.answer_callback_query(callback_query_id=query.id, text=answer, request_timeout=5)
    except _TG_ERRORS:
        log.info("telegram: could not answer auth button")
    if edited and query.message is not None:
        try:
            await bot.edit_message_text(
                chat_id=query.message.chat.id,
                message_id=query.message.message_id,
                text=edited,
                reply_markup=None,
                request_timeout=5,
            )
        except _TG_ERRORS:
            log.info("telegram: could not edit auth message")


async def _answer_track_button(shared: telegram.SharedBot, bot: Bot, query: CallbackQuery) -> None:
    data = query.data or ""
    if data.startswith(("tg_auth_ok:", "tg_auth_no:")):
        await _answer_auth_button(shared, bot, query)
        return
    is_playlist = data.startswith(("pl_like:", "pl_queue:"))
    enqueue_item = data.startswith(("queue:", "pl_queue:"))
    try:
        async with session_scope() as s:
            user_id, text = await (_playlist_action(s, shared, query) if is_playlist else _track_action(s, shared, query))
    except (*EXTERNAL_ERRORS, SQLAlchemyError, ValueError) as exc:
        log.warning("telegram: button failed: %s", type(exc).__name__)
        target = "очередь" if enqueue_item else ("медиатеку" if is_playlist else "Любимое")
        text = f"Не удалось добавить в {target}. Попробуйте ещё раз"
    else:
        if user_id is not None:
            if enqueue_item:
                playback_queue.publish(user_id)
            elif is_playlist:
                bus.publish(user_id, "library", {"kind": "playlist"})
            else:
                bus.publish(user_id, "library", {"kind": "starred"})
    try:
        await bot.answer_callback_query(callback_query_id=query.id, text=text, request_timeout=5)
    except _TG_ERRORS:
        log.info("telegram: could not answer button")


async def _read(shared: telegram.SharedBot, bot: Bot, wait: int) -> int:
    updates = await bot.get_updates(offset=_offsets.get(shared.id), timeout=wait, limit=100,
                                    allowed_updates=["message", "my_chat_member", "callback_query"],
                                    request_timeout=wait + 15)
    for item in updates:
        reply = None
        if query := item.callback_query:
            await _answer_track_button(shared, bot, query)
        else:
            async with session_scope() as s:
                reply = await _apply(s, shared, bot, item)
        _offsets[shared.id] = item.update_id + 1
        if reply:
            await _reply(bot, *reply)
    return len(updates)


async def sync(shared: telegram.SharedBot) -> None:
    """Read updates on request only when the background listener is disabled."""
    if get_settings().disable_background:
        async with _poll_lock, telegram.bot_of(shared.token) as bot:
            await _read(shared, bot, 0)


async def _sync_photos_safe(shared: telegram.SharedBot, bot: Bot) -> None:
    try:
        await sync_linked_account_photos(shared, bot=bot)
    except (telegram.TelegramError, *_TG_ERRORS, SQLAlchemyError) as exc:
        log.debug("telegram_chats: photo sync failed: %r", exc)


async def poll() -> None:
    last_photo_sync = -3600.0
    while True:
        try:
            shared = await telegram.shared_bot()
            if shared is None:
                return
            async with telegram.bot_of(shared.token, POLL_S + 30) as bot:
                while True:
                    now_mono = time.monotonic()
                    if now_mono - last_photo_sync >= 3600:
                        last_photo_sync = now_mono
                        await _sync_photos_safe(shared, bot)
                    if await _read(shared, bot, POLL_S) > 0:
                        await _sync_photos_safe(shared, bot)
        except telegram.TelegramError as exc:
            log.info("telegram: shared bot is not polled: %s", exc)
            await asyncio.sleep(60)
        except Exception as exc:
            log.warning("telegram: shared bot polling failed: %s", type(exc).__name__)
            await asyncio.sleep(60)
