"""Delegated Telegram single-track delivery (`POST /api/ext/v1/social/send-track`).

Runs in the worker runtime (`hub-worker`, or combined single-process `app.main` in dev/tests) so `aiogram`
and `ffmpeg` (`telegram_deferred.deliver_single_track`) stay completely out of `app.api.main_api`.
"""

from __future__ import annotations

import logging
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Literal

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramNotFound
from fastapi import HTTPException
from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import external_api, telegram, telegram_chats, telegram_deferred
from app.library.files import main_of
from app.library.tracks import by_ref
from app.lyrics import service as lyrics_service
from app.models.accounts import User
from app.models.integrations import TelegramAccount, TelegramGroup
from app.models.library import Track
from app.permissions import effective_role
from app.schema import Schema

log = logging.getLogger(__name__)

SendTrackReason = Literal["bot_not_configured", "bot_not_in_chat"]

_CHAT_USERNAME_RE = re.compile(r"^@[A-Za-z][A-Za-z0-9_]{3,63}$")
_ALLOWED_CHAT_KINDS = frozenset({"group", "supergroup", "channel"})
_TG_INT64_MAX = 2**63 - 1
_PRESENCE_POS_TTL_S = 120.0
_PRESENCE_NEG_TTL_S = 30.0
_PRESENCE_CACHE_MAX = 2048
_NON_ADMIN_WINDOW_S = 60.0
_NON_ADMIN_MAX_PROBES = 30


@dataclass(frozen=True, slots=True)
class _CachedPresence:
    allowed: bool
    chat_kind: str
    group_audio_ok: bool
    canonical_chat_id: str
    expires_mono: float


_bot_chat_presence: OrderedDict[tuple[str, str], _CachedPresence] = OrderedDict()
_non_admin_probes: dict[int, deque[float]] = {}


def clear_bot_chat_cache() -> None:
    _bot_chat_presence.clear()
    _non_admin_probes.clear()


def _check_non_admin_rate_limit(user_id: int) -> None:
    now = time.monotonic()
    if len(_non_admin_probes) > 2048:
        for uid in [k for k, q in _non_admin_probes.items() if not q or now - q[-1] > _NON_ADMIN_WINDOW_S]:
            _non_admin_probes.pop(uid, None)
    q = _non_admin_probes.setdefault(user_id, deque())
    while q and now - q[0] > _NON_ADMIN_WINDOW_S:
        q.popleft()
    if len(q) >= _NON_ADMIN_MAX_PROBES:
        raise HTTPException(429, "Слишком много запросов отправки в Telegram — подождите минуту")
    q.append(now)


def _cache_key_str(chat_str: str) -> str:
    return chat_str.lower() if chat_str.startswith("@") else chat_str


def _store_presence(
    bot_id: str,
    chat_str: str,
    *,
    allowed: bool,
    chat_kind: str = "",
    group_audio_ok: bool = True,
    canonical_chat_id: str = "",
) -> None:
    now = time.monotonic()
    ttl = _PRESENCE_POS_TTL_S if allowed else _PRESENCE_NEG_TTL_S
    canonical = canonical_chat_id or _cache_key_str(chat_str)
    entry = _CachedPresence(
        allowed=allowed,
        chat_kind=chat_kind,
        group_audio_ok=group_audio_ok,
        canonical_chat_id=canonical,
        expires_mono=now + ttl,
    )
    keys = dict.fromkeys(((bot_id, _cache_key_str(chat_str)), (bot_id, _cache_key_str(canonical))))
    for key in keys:
        if key not in _bot_chat_presence and len(_bot_chat_presence) >= _PRESENCE_CACHE_MAX:
            for ck in [k for k, v in _bot_chat_presence.items() if v.expires_mono <= now]:
                _bot_chat_presence.pop(ck, None)
            while len(_bot_chat_presence) >= _PRESENCE_CACHE_MAX:
                _bot_chat_presence.popitem(last=False)
        _bot_chat_presence[key] = entry
        _bot_chat_presence.move_to_end(key)


def _invalidate_presence(bot_id: str, chat_str: str) -> None:
    existing = _bot_chat_presence.get((bot_id, _cache_key_str(chat_str)))
    canonical = existing.canonical_chat_id if existing is not None else ""
    _store_presence(bot_id, chat_str, allowed=False, canonical_chat_id=canonical)


def _read_cached_presence(bot_id: str, chat_str: str) -> _CachedPresence | None:
    key = (bot_id, _cache_key_str(chat_str))
    entry = _bot_chat_presence.get(key)
    if entry is None:
        return None
    if entry.expires_mono <= time.monotonic():
        _bot_chat_presence.pop(key, None)
        return None
    _bot_chat_presence.move_to_end(key)
    return entry


class ExtSendTrackIn(Schema):
    chat_id: int | str
    ref: str | None = Field(default=None, max_length=255)
    q: str | None = Field(default=None, max_length=512)
    anonymous: bool = True
    with_lyrics: bool = False
    sender_telegram_id: int | None = Field(default=None, gt=0, le=_TG_INT64_MAX)
    reply_to_message_id: int | None = Field(default=None, gt=0, le=2_147_483_647)
    record_share_log: bool = False

    @field_validator("chat_id", "sender_telegram_id", "reply_to_message_id", mode="before")
    @classmethod
    def _reject_bool_ids(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Boolean values are not valid Telegram identifiers")
        return value


class ExtSendTrackOut(Schema):
    ok: bool
    sent_via_bot: bool
    queued: bool = False
    reason: SendTrackReason | None = None
    ref: str | None = None
    artist: str | None = None
    title: str | None = None


def _normalize_chat_id(raw: int | str) -> tuple[str, int | str, bool]:
    """Validate `chat_id` and return `(canonical_str, aiogram_target, is_positive_private_dm)`."""
    text = str(raw).strip()
    if not text or len(text) > 64:
        raise HTTPException(400, "Неверный chat_id")
    if text.startswith("-"):
        digits = text[1:]
        if not digits or not digits.isascii() or not digits.isdigit():
            raise HTTPException(400, "Неверный chat_id")
        val = int(digits)
        if not (1 <= val <= _TG_INT64_MAX):
            raise HTTPException(400, "Неверный chat_id")
        return f"-{val}", -val, False
    if text.isascii() and text.isdigit():
        val = int(text)
        if not (1 <= val <= _TG_INT64_MAX):
            raise HTTPException(400, "Неверный chat_id")
        return str(val), val, True
    if _CHAT_USERNAME_RE.fullmatch(text):
        return text, text, False
    raise HTTPException(400, "Неверный chat_id")


def _member_status(member: object) -> str:
    raw = getattr(member, "status", "")
    return str(getattr(raw, "value", raw) or "")


def _chat_default_audio_allowed(chat_obj: object) -> bool:
    perms = getattr(chat_obj, "permissions", None)
    if perms is None:
        return True
    can_audios = getattr(perms, "can_send_audios", None)
    if can_audios is False:
        return False
    if can_audios is None and getattr(perms, "can_send_messages", None) is False:
        return False
    return True


def _bot_member_can_post(member: object, *, chat_kind: str, group_audio_ok: bool) -> bool:
    if chat_kind not in _ALLOWED_CHAT_KINDS:
        return False
    st = _member_status(member)
    if st == "creator":
        return True
    if st == "administrator":
        if chat_kind == "channel":
            return bool(getattr(member, "can_post_messages", False))
        return getattr(member, "can_post_messages", None) is not False
    if st == "member":
        return chat_kind != "channel" and group_audio_ok
    if st == "restricted":
        return (
            chat_kind != "channel"
            and bool(getattr(member, "is_member", False))
            and getattr(member, "can_send_audios", None) is not False
            and getattr(member, "can_send_messages", None) is not False
        )
    return False


def _user_member_can_send(member: object, *, chat_kind: str, group_audio_ok: bool) -> bool:
    if chat_kind not in _ALLOWED_CHAT_KINDS:
        return False
    st = _member_status(member)
    if chat_kind == "channel":
        return st == "creator" or (st == "administrator" and bool(getattr(member, "can_post_messages", False)))
    if st in ("creator", "administrator"):
        return True
    if st == "member":
        return group_audio_ok
    return (
        st == "restricted"
        and bool(getattr(member, "is_member", False))
        and getattr(member, "can_send_audios", None) is not False
        and getattr(member, "can_send_messages", None) is not False
    )


async def _check_bot_and_user_access(
    s: AsyncSession,
    bot: telegram.SharedBot,
    chat_str: str,
    chat_target: int | str,
    *,
    is_admin_caller: bool,
    caller_tg_id: str | None,
) -> tuple[bool, str]:
    """Return `(allowed, canonical_chat_id)` if `bot` can post in `chat_str`; enforce non-admin membership via `403`."""
    group_row = await s.scalar(
        select(TelegramGroup).where(TelegramGroup.bot_id == bot.id, TelegramGroup.chat_id == chat_str)
    )
    db_kind = group_row.kind if (group_row is not None and group_row.kind in _ALLOWED_CHAT_KINDS) else ""

    cached = _read_cached_presence(bot.id, chat_str)
    if cached is not None and not cached.allowed:
        return False, chat_str
    if cached is not None and cached.allowed and is_admin_caller:
        return True, cached.canonical_chat_id

    await s.commit()
    try:
        async with telegram.bot_of(bot.token, 10) as client:
            if cached is None:
                try:
                    bot_member = await client.get_chat_member(chat_id=chat_target, user_id=int(bot.id))
                except (TelegramForbiddenError, TelegramNotFound):
                    _store_presence(bot.id, chat_str, allowed=False)
                    return False, chat_str
                except TelegramBadRequest as exc:
                    if telegram.is_chat_inaccessible_error(exc) or "member not found" in (exc.message or "").lower():
                        _store_presence(bot.id, chat_str, allowed=False)
                    return False, chat_str

                eff_kind = db_kind
                group_audio_ok = True
                canonical_id = chat_str
                try:
                    chat_obj = await client.get_chat(chat_id=chat_target)
                    raw_type = getattr(chat_obj, "type", "")
                    fetched_kind = str(getattr(raw_type, "value", raw_type) or "")
                    if fetched_kind:
                        eff_kind = fetched_kind
                    raw_cid = getattr(chat_obj, "id", None)
                    if isinstance(raw_cid, int) and not isinstance(raw_cid, bool):
                        canonical_id = str(raw_cid)
                    group_audio_ok = _chat_default_audio_allowed(chat_obj)
                except (TelegramForbiddenError, TelegramNotFound):
                    _store_presence(bot.id, chat_str, allowed=False)
                    return False, chat_str
                except TelegramBadRequest as exc:
                    if telegram.is_chat_inaccessible_error(exc):
                        _store_presence(bot.id, chat_str, allowed=False)
                    return False, chat_str

                if not _bot_member_can_post(bot_member, chat_kind=eff_kind, group_audio_ok=group_audio_ok):
                    _store_presence(bot.id, chat_str, allowed=False, canonical_chat_id=canonical_id)
                    return False, canonical_id

                _store_presence(
                    bot.id,
                    chat_str,
                    allowed=True,
                    chat_kind=eff_kind,
                    group_audio_ok=group_audio_ok,
                    canonical_chat_id=canonical_id,
                )
                cached = _read_cached_presence(bot.id, chat_str)

            assert cached is not None
            if not is_admin_caller:
                if not caller_tg_id:
                    raise HTTPException(403, "Подключите Telegram к аккаунту HomeMusic для отправки в чаты")
                try:
                    user_member = await client.get_chat_member(chat_id=chat_target, user_id=int(caller_tg_id))
                except TelegramAPIError as exc:
                    raise HTTPException(403, "Отправка в этот чат недоступна для вашего аккаунта") from exc
                if not _user_member_can_send(
                    user_member,
                    chat_kind=cached.chat_kind,
                    group_audio_ok=cached.group_audio_ok,
                ):
                    raise HTTPException(403, "Отправка в этот чат недоступна для вашего аккаунта")
            return True, cached.canonical_chat_id
    except telegram.TelegramError as exc:
        if exc.chat_inaccessible:
            _store_presence(bot.id, chat_str, allowed=False)
            return False, chat_str
        raise HTTPException(502, str(exc)) from exc


async def _resolve_library_track(s: AsyncSession, norm_ref: str) -> Track | None:
    if norm_ref.startswith("nd:") and norm_ref[3:]:
        return await lyrics_service.track_of(s, nd_song_id=norm_ref[3:])
    track = await by_ref(s, norm_ref)
    if track is not None:
        return track
    try:
        return await lyrics_service.track_of(s, ref=norm_ref)
    except ValueError:
        return None


async def send_track_via_bot(
    s: AsyncSession,
    user: User,
    body: ExtSendTrackIn,
    *,
    is_pat: bool = False,
) -> ExtSendTrackOut:
    """Deliver an audio track to `body.chat_id` through the Hub's shared Telegram bot with graceful fallback."""
    chat_str, chat_target, is_private_dm = _normalize_chat_id(body.chat_id)
    raw_ref = (body.ref or "").strip()
    raw_q = (body.q or "").strip()
    if not raw_ref and not raw_q:
        raise HTTPException(400, "Укажите ref трека или поисковый запрос q")
    norm_ref = external_api.normalize_ref(raw_ref) if raw_ref else None

    is_admin = bool(user.is_admin or effective_role(user) == "admin")
    if not is_admin:
        _check_non_admin_rate_limit(user.id)

    await s.commit()
    try:
        bot = await telegram.shared_bot()
    except telegram.TelegramError as exc:
        log.warning("external send-track: shared bot unavailable: %s", exc)
        return ExtSendTrackOut(ok=False, sent_via_bot=False, queued=False, reason="bot_not_configured")
    if bot is None:
        return ExtSendTrackOut(ok=False, sent_via_bot=False, queued=False, reason="bot_not_configured")

    if is_private_dm:
        return ExtSendTrackOut(ok=False, sent_via_bot=False, queued=False, reason="bot_not_in_chat")

    caller_acct = await telegram_chats.account(s, user.id, bot)
    caller_tg_id = caller_acct.telegram_id if caller_acct is not None else None
    if not is_admin:
        if not caller_tg_id:
            raise HTTPException(403, "Подключите Telegram к аккаунту HomeMusic для отправки в чаты")
        if body.sender_telegram_id is not None and str(body.sender_telegram_id) != caller_tg_id:
            raise HTTPException(403, "Нельзя отправлять треки от имени другого Telegram-аккаунта")

    in_chat, target_chat_id = await _check_bot_and_user_access(
        s,
        bot,
        chat_str,
        chat_target,
        is_admin_caller=is_admin,
        caller_tg_id=caller_tg_id,
    )
    if not in_chat:
        return ExtSendTrackOut(ok=False, sent_via_bot=False, queued=False, reason="bot_not_in_chat")

    hint_artist: str | None = None
    hint_title: str | None = None
    if norm_ref is None:
        await s.commit()
        search_res = await external_api.search_tracks(s, user, raw_q, limit=5, include_personal=not is_pat)
        if not search_res.items:
            raise HTTPException(404, "Трек не найден")
        best = search_res.items[0]
        norm_ref = external_api.normalize_ref(best.ref)
        hint_artist = best.artist
        hint_title = best.title

    eff_sender_id = ""
    eff_sender_username: str | None = None
    if body.sender_telegram_id is not None:
        eff_sender_id = str(body.sender_telegram_id)
        eff_sender_username = await s.scalar(
            select(User.nd_username)
            .join(TelegramAccount, TelegramAccount.user_id == User.id)
            .where(TelegramAccount.bot_id == bot.id, TelegramAccount.telegram_id == eff_sender_id)
        )
    elif caller_tg_id:
        eff_sender_id = caller_tg_id
        eff_sender_username = user.nd_username

    eff_anonymous = body.anonymous or not eff_sender_id

    track = await _resolve_library_track(s, norm_ref)
    if track is not None and track.personal_only and (is_pat or track.created_by != user.id):
        raise HTTPException(404, "Трек не найден")

    main_file = await main_of(s, track.id) if track is not None else None
    await s.commit()
    if track is None or main_file is None or not main_file.path:
        queued = await telegram_deferred.enqueue_deferred_track_send_details(
            s,
            user=user,
            track=track,
            raw_ref=norm_ref,
            target_chat_id=target_chat_id,
            sender_id=eff_sender_id,
            sender_username=eff_sender_username,
            anonymous=eff_anonymous,
            want_lyrics=body.with_lyrics,
            reply_to_message_id=body.reply_to_message_id,
            record_share_log=body.record_share_log,
            notify_sender_on_fail=False,
            fallback_artist=hint_artist,
            fallback_title=hint_title,
        )
        return ExtSendTrackOut(
            ok=True,
            sent_via_bot=True,
            queued=True,
            reason=None,
            ref=queued.ref,
            artist=queued.artist or None,
            title=queued.title or None,
        )

    try:
        await telegram_deferred.deliver_single_track(
            s,
            bot_token=bot.token,
            track=track,
            rel_path=main_file.path,
            target_chat_id=target_chat_id,
            sender_id=eff_sender_id,
            sender_username=eff_sender_username,
            anonymous=eff_anonymous,
            want_lyrics=body.with_lyrics,
            reply_to_message_id=body.reply_to_message_id,
            record_share_log=body.record_share_log,
        )
    except HTTPException as exc:
        cause = exc.__cause__
        if isinstance(cause, telegram.TelegramError) and cause.chat_inaccessible:
            _invalidate_presence(bot.id, chat_str)
            return ExtSendTrackOut(ok=False, sent_via_bot=False, queued=False, reason="bot_not_in_chat")
        raise

    return ExtSendTrackOut(
        ok=True,
        sent_via_bot=True,
        queued=False,
        reason=None,
        ref=norm_ref or f"lib:{track.id}",
        artist=track.artist or None,
        title=track.title or None,
    )
