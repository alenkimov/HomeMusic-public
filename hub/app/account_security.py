"""Account security: email binding, password change/reset, 1-tap Telegram login, and session revocation.

Deliberately free of `aiogram` imports so the split `hub` API process (`app.api.main_api`) can resolve the bot
username and deliver security DMs through `app.net.make_client` (`api.telegram.org` proxy & journal routing).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import HTTPException, Request
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts, auth, guard, links, mailer, net
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.library.navidrome import NavidromeAdmin
from app.models.accounts import (
    AuthChallenge,
    EmailCode,
    EmailCodePurpose,
    Session,
    User,
    UserPasskey,
)
from app.models.base import utcnow
from app.models.integrations import TelegramAccount
from app.security import decrypt, encrypt, hash_token

log = logging.getLogger(__name__)

TelegramLoginStatus = Literal["pending", "approved", "rejected", "expired"]
SessionIdleDays = Literal[7, 30, 90, 180, 365]

TG_LOGIN_TTL_S = 300
QR_LOGIN_TTL_S = 180
ONLINE_WINDOW = timedelta(minutes=5)
ALLOWED_SESSION_IDLE_DAYS: tuple[int, ...] = (7, 30, 90, 180, 365)
_QR_CODE_RE = re.compile(r"^qr_[A-Za-z0-9_\-]{16,120}$")
_TEMP_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"

# Keyed by sha256(bot_token) -> (bot_id, bot_username) so raw tokens are never stored as dict keys.
_bot_info_cache: dict[str, tuple[str, str]] = {}


@dataclass(frozen=True, slots=True)
class SecurityStatus:
    email: str | None
    email_configured: bool
    telegram_configured: bool
    telegram_linked: bool
    telegram_name: str | None
    telegram_bot_username: str | None
    passkeys_count: int
    sessions_count: int


@dataclass(frozen=True, slots=True)
class TelegramLoginStartResult:
    poll_token: str
    start_url: str
    bot_username: str
    expires_in: int


@dataclass(frozen=True, slots=True)
class SessionItem:
    session_key: str
    platform: str | None
    device_name: str | None
    client_label: str | None
    location_label: str | None
    created_at: datetime
    last_seen_at: datetime
    is_online: bool
    is_current: bool


@dataclass(frozen=True, slots=True)
class SessionsSnapshot:
    idle_days: int
    current: SessionItem | None
    others: list[SessionItem]


@dataclass(frozen=True, slots=True)
class QrLoginStartResult:
    poll_token: str
    qr_code: str
    qr_url: str
    expires_in: int


@dataclass(frozen=True, slots=True)
class QrLoginInspectResult:
    valid: bool
    device_name: str | None = None
    client_label: str | None = None
    location_label: str | None = None
    expires_at: datetime | None = None


def clear_telegram_bot_cache() -> None:
    _bot_info_cache.clear()


def bot_token() -> str:
    return get_settings().telegram_bot_token.strip()


async def get_telegram_bot_info() -> tuple[str, str] | None:
    """Resolve and cache `(bot_id, bot_username)` via Telegram Bot HTTP API without importing `aiogram`."""
    token = bot_token()
    if not token:
        return None
    cache_key = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if cached := _bot_info_cache.get(cache_key):
        return cached
    try:
        async with net.make_client(timeout=10.0) as client:
            r = await client.get(f"https://api.telegram.org/bot{token}/getMe")
        if r.status_code != 200:
            log.warning("telegram getMe returned status %s", r.status_code)
            return None
        body = r.json()
        result = body.get("result") if isinstance(body, dict) and body.get("ok") else None
        if not isinstance(result, dict):
            return None
        bot_id, username = result.get("id"), result.get("username")
        if bot_id is None or not isinstance(username, str) or not username:
            return None
        info = (str(bot_id), username)
        _bot_info_cache[cache_key] = info
        return info
    except (httpx.HTTPError, ValueError, KeyError, OSError) as exc:
        log.warning("telegram getMe failed: %s", type(exc).__name__)
        return None


async def send_telegram_security_dm(telegram_id: str, text: str) -> bool:
    """Send a plain security DM to a linked Telegram user via Bot HTTP API (never logs the token URL)."""
    token = bot_token()
    if not token or not telegram_id:
        return False
    try:
        chat_id = int(telegram_id)
    except ValueError:
        return False
    try:
        async with net.make_client(timeout=10.0) as client:
            r = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": text},
            )
        if r.status_code != 200:
            log.warning("telegram security DM returned status %s", r.status_code)
            return False
        body = r.json()
        return isinstance(body, dict) and body.get("ok") is True
    except (httpx.HTTPError, ValueError, OSError) as exc:
        log.warning("telegram security DM failed: %s", type(exc).__name__)
        return False


def device_label_from_ua(user_agent: str) -> str:
    ua = (user_agent or "").lower()
    if "iphone" in ua:
        platform = "iPhone"
    elif "ipad" in ua:
        platform = "iPad"
    elif "android" in ua:
        platform = "Android"
    elif "windows" in ua:
        platform = "Windows"
    elif "macintosh" in ua or "mac os" in ua:
        platform = "Mac"
    elif "linux" in ua:
        platform = "Linux"
    else:
        platform = "Браузер"

    if "homemusic" in ua:
        browser = "HomeMusic"
    elif "edg/" in ua or "edga/" in ua or "edgios/" in ua:
        browser = "Edge"
    elif "firefox/" in ua or "fxios/" in ua:
        browser = "Firefox"
    elif "opr/" in ua or "opera" in ua:
        browser = "Opera"
    elif "chrome/" in ua or "crios/" in ua:
        browser = "Chrome"
    elif "safari/" in ua:
        browser = "Safari"
    else:
        browser = ""

    return f"{platform} · {browser}" if browser else platform


def tg_auth_button_data(challenge_id: str, approve: bool) -> str:
    """Build HMAC-signed callback_data (<= 64 bytes) for anti-phishing Telegram login confirmation."""
    prefix = "tg_auth_ok" if approve else "tg_auth_no"
    short_id = challenge_id[:24]
    key = get_settings().hub_secret_key.encode("ascii")
    sig = hmac.digest(key, f"tg_login_confirm:{prefix}:{short_id}".encode("ascii"), "sha256")[:8].hex()
    return f"{prefix}:{short_id}:{sig}"


def verify_tg_auth_button_data(data: str, challenge_id: str, approve: bool) -> bool:
    return hmac.compare_digest(data, tg_auth_button_data(challenge_id, approve))


def generate_temp_password(length: int = 10) -> str:
    chars = [secrets.choice(_TEMP_PASSWORD_ALPHABET) for _ in range(max(length, accounts.MIN_PASSWORD))]
    if not any(ch.isdigit() for ch in chars):
        chars[-1] = secrets.choice("23456789")
    return "".join(chars)


def session_key_for(session_id: str) -> str:
    """Derive an opaque non-secret identifier for a session row without exposing its stored token hash."""
    key = get_settings().hub_secret_key.encode()
    return hmac.new(key, f"sess:{session_id}".encode(), hashlib.sha256).hexdigest()[:20]


async def _prune_user_sessions(
    s: AsyncSession,
    user_id: int,
    idle_days: int | None,
    now: datetime,
    *,
    keep_token_hash: str | None = None,
) -> None:
    cutoff = auth.session_idle_cutoff(now, idle_days)
    conds = [
        Session.user_id == user_id,
        or_(
            Session.expires_at < now,
            and_(Session.last_seen_at < cutoff, Session.created_at < cutoff),
        ),
    ]
    if keep_token_hash is not None:
        conds.append(Session.id != keep_token_hash)
    await s.execute(delete(Session).where(*conds))


async def _active_sessions_count(s: AsyncSession, user_id: int, idle_days: int | None = None) -> int:
    now = utcnow()
    if idle_days is None:
        idle_days = await s.scalar(select(User.session_idle_days).where(User.id == user_id))
    cutoff = auth.session_idle_cutoff(now, idle_days)
    count = await s.scalar(
        select(func.count(Session.id)).where(
            Session.user_id == user_id,
            Session.expires_at >= now,
            or_(Session.last_seen_at >= cutoff, Session.created_at >= cutoff),
        )
    )
    return int(count or 0)


def _session_item(sess: Session, now: datetime, is_current: bool) -> SessionItem:
    return SessionItem(
        session_key=session_key_for(sess.id),
        platform=sess.platform or "web",
        device_name=sess.device_name or "Браузер",
        client_label=sess.client_label,
        location_label=sess.location_label,
        created_at=sess.created_at,
        last_seen_at=sess.last_seen_at,
        is_online=(now - sess.last_seen_at) <= ONLINE_WINDOW,
        is_current=is_current,
    )


async def list_user_sessions(
    s: AsyncSession,
    user: User,
    current_token: str | None,
    *,
    prune: bool = True,
) -> SessionsSnapshot:
    now = utcnow()
    db_user = await s.get(User, user.id) or user
    idle_days = db_user.session_idle_days or auth.DEFAULT_SESSION_IDLE_DAYS
    current_hash = hash_token(current_token) if current_token else None
    if prune:
        await _prune_user_sessions(s, db_user.id, idle_days, now, keep_token_hash=current_hash)
        await s.commit()
    rows = list(
        (
            await s.scalars(
                select(Session)
                .where(Session.user_id == db_user.id)
                .order_by(Session.last_seen_at.desc(), Session.created_at.desc())
            )
        ).all()
    )
    current_item: SessionItem | None = None
    others: list[SessionItem] = []
    for row in rows:
        is_cur = current_hash is not None and hmac.compare_digest(row.id, current_hash)
        item = _session_item(row, now, is_cur)
        if is_cur:
            current_item = item
        else:
            others.append(item)
    return SessionsSnapshot(idle_days=idle_days, current=current_item, others=others)


async def revoke_user_session(
    s: AsyncSession,
    user: User,
    session_key: str,
    current_token: str | None,
) -> SessionsSnapshot:
    current_hash = hash_token(current_token) if current_token else None
    rows = list((await s.scalars(select(Session).where(Session.user_id == user.id))).all())
    target = next((r for r in rows if hmac.compare_digest(session_key_for(r.id), session_key.strip())), None)
    if target is None:
        raise HTTPException(404, "Сеанс не найден")
    if current_hash is not None and hmac.compare_digest(target.id, current_hash):
        raise HTTPException(400, "Текущий сеанс завершается кнопкой «Выйти»")
    target_id = target.id
    await s.execute(delete(Session).where(Session.id == target_id, Session.user_id == user.id))
    await s.commit()
    auth.invalidate_auth_cache(token_hash=target_id)
    return await list_user_sessions(s, user, current_token)


async def update_session_idle_ttl(
    s: AsyncSession,
    user: User,
    idle_days: int,
    current_token: str | None,
) -> SessionsSnapshot:
    if idle_days not in ALLOWED_SESSION_IDLE_DAYS:
        raise HTTPException(400, "Недопустимый срок неактивности сеанса")
    db_user = await s.get(User, user.id)
    if db_user is None:
        raise HTTPException(404, "Аккаунт не найден")
    db_user.session_idle_days = idle_days
    now = utcnow()
    current_hash = hash_token(current_token) if current_token else None
    await _prune_user_sessions(s, db_user.id, idle_days, now, keep_token_hash=current_hash)
    await s.commit()
    auth.invalidate_auth_cache(user_id=db_user.id)
    return await list_user_sessions(s, db_user, current_token, prune=False)


async def linked_tg(s: AsyncSession, user_id: int) -> TelegramAccount | None:
    return await s.scalar(
        select(TelegramAccount).where(
            TelegramAccount.user_id == user_id,
            TelegramAccount.telegram_id.is_not(None),
        )
    )


async def security_status(s: AsyncSession, user: User) -> SecurityStatus:
    db_user = await s.get(User, user.id) or user
    tg_configured = bool(bot_token())
    tg_acct = await linked_tg(s, db_user.id)
    bot_info = await get_telegram_bot_info() if tg_configured else None
    passkeys_count = int(
        await s.scalar(select(func.count(UserPasskey.id)).where(UserPasskey.user_id == db_user.id)) or 0
    )
    sessions_count = await _active_sessions_count(s, db_user.id, db_user.session_idle_days)
    return SecurityStatus(
        email=db_user.email,
        email_configured=mailer.configured(),
        telegram_configured=tg_configured,
        telegram_linked=tg_acct is not None,
        telegram_name=tg_acct.name if tg_acct is not None else None,
        telegram_bot_username=bot_info[1] if bot_info is not None else None,
        passkeys_count=passkeys_count,
        sessions_count=sessions_count,
    )


def _verify_current_password(
    address: str | None,
    user: User,
    current_password: str | None,
    *,
    missing_msg: str,
) -> None:
    if not current_password:
        raise HTTPException(400, missing_msg)
    guard.check(address, user.nd_username)
    if not hmac.compare_digest(decrypt(user.nd_password_enc), current_password):
        guard.wrong(address, user.nd_username)
        raise HTTPException(401, "Неверный текущий пароль")
    guard.right(user.nd_username)


async def check_email_limits(s: AsyncSession, email: str, now: datetime) -> None:
    settings = get_settings()
    recent = list(
        (
            await s.scalars(
                select(EmailCode.created_at).where(
                    EmailCode.email == email,
                    EmailCode.created_at >= now - timedelta(hours=1),
                )
            )
        ).all()
    )
    if recent and (wait := accounts.EMAIL_RESEND_S - int((now - max(recent)).total_seconds())) > 0:
        raise HTTPException(429, f"Письмо уже отправлено. Новое можно запросить через {wait} с")
    if len(recent) >= accounts.EMAIL_HOURLY:
        raise HTTPException(429, "Слишком много писем на этот адрес. Попробуйте через час")
    today = int(
        await s.scalar(select(func.count(EmailCode.id)).where(EmailCode.created_at >= now - timedelta(days=1))) or 0
    )
    if today >= settings.email_daily_limit:
        log.warning("email daily limit %s reached", settings.email_daily_limit)
        raise HTTPException(503, "Сегодня сервер уже отправил все письма. Попробуйте завтра")


async def _send_email_notice(to: str, subject: str, text: str) -> None:
    if not to or not mailer.configured():
        return
    try:
        await mailer.send(to, subject, text)
    except mailer.MailError as exc:
        log.warning("security email notice failed: %s", type(exc).__name__)


async def notify_password_changed(username: str, email: str | None, telegram_id: str | None) -> None:
    if email:
        await _send_email_notice(
            email,
            "Пароль HomeMusic изменён",
            f"Пароль вашего аккаунта HomeMusic ({username}) был изменён.\n\n"
            "Если это были не вы, срочно обратитесь к администратору сервера.\n",
        )
    if telegram_id and bot_token():
        await send_telegram_security_dm(
            telegram_id,
            f"Пароль вашего аккаунта HomeMusic ({username}) был изменён. "
            "Если это были не вы, срочно обратитесь к администратору.",
        )


async def send_bind_email_code(
    user: User,
    email: str,
    current_password: str | None,
    address: str | None,
) -> int:
    if not mailer.configured():
        raise HTTPException(409, "Отправка писем на сервере ещё не настроена администратором")
    if user.email:
        _verify_current_password(
            address,
            user,
            current_password,
            missing_msg="Введите текущий пароль, чтобы изменить привязанную почту",
        )
    norm_email = accounts.normalize_email(email)
    if len(norm_email) > 320 or not accounts.EMAIL_RE.match(norm_email):
        raise HTTPException(400, "Проверьте адрес почты")
    if user.email and norm_email == user.email:
        raise HTTPException(400, "Эта почта уже привязана к вашему аккаунту")

    settings = get_settings()
    code = f"{secrets.randbelow(10**6):06d}"
    now = utcnow()
    async with session_scope() as s:
        taken = await s.scalar(select(User.id).where(User.email == norm_email, User.id != user.id))
        if taken is not None:
            raise HTTPException(409, "Эта почта уже привязана к другому аккаунту")
        await check_email_limits(s, norm_email, now)
        await s.execute(
            update(EmailCode)
            .where(
                EmailCode.email == norm_email,
                EmailCode.purpose == "bind",
                EmailCode.user_id == user.id,
                EmailCode.used_at.is_(None),
            )
            .values(used_at=now)
        )
        row = EmailCode(
            email=norm_email,
            purpose="bind",
            user_id=user.id,
            code_hash=accounts._code_hash(norm_email, code, "bind"),
            expires_at=now + timedelta(minutes=settings.email_code_minutes),
        )
        s.add(row)
        await s.flush()
        row_id = row.id

    text = (
        f"Код для привязки почты к аккаунту HomeMusic ({user.nd_username}): {code}\n\n"
        f"Код действует {settings.email_code_minutes} минут.\n"
        "Если вы не запрашивали привязку почты, просто проигнорируйте это письмо.\n"
    )
    try:
        await mailer.send(norm_email, f"Код HomeMusic: {code}", text)
    except mailer.MailError as exc:
        async with session_scope() as s:
            await s.execute(delete(EmailCode).where(EmailCode.id == row_id))
        raise HTTPException(502, "Не удалось отправить письмо. Проверьте адрес или попробуйте позже") from exc
    return accounts.EMAIL_RESEND_S


async def consume_user_email_code(
    s: AsyncSession,
    *,
    user_id: int,
    email: str,
    purpose: EmailCodePurpose,
    code: str,
) -> None:
    row = (
        await s.execute(
            select(EmailCode)
            .where(
                EmailCode.email == email,
                EmailCode.purpose == purpose,
                EmailCode.user_id == user_id,
                EmailCode.used_at.is_(None),
                EmailCode.attempts < accounts.EMAIL_ATTEMPTS,
            )
            .order_by(EmailCode.id.desc())
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None or row.expires_at < utcnow():
        raise HTTPException(400, "Код устарел или уже использован: запросите новое письмо")
    digits = re.sub(r"\D", "", code)
    if not hmac.compare_digest(row.code_hash, accounts._code_hash(email, digits, purpose)):
        row.attempts = row.attempts + 1
        left = accounts.EMAIL_ATTEMPTS - row.attempts
        if left <= 0:
            row.used_at = utcnow()
        await s.commit()
        detail = f"Неверный код: осталось попыток — {left}" if left > 0 else "Неверный код. Запросите новое письмо"
        raise HTTPException(400, detail)
    row.used_at = utcnow()
    await s.flush()


async def verify_bind_email_code(
    s: AsyncSession,
    user: User,
    email: str,
    code: str,
    address: str | None = None,
) -> SecurityStatus:
    guard_key = f"bind_verify:{user.id}"
    guard.check(address, guard_key)
    norm_email = accounts.normalize_email(email)
    try:
        await consume_user_email_code(s, user_id=user.id, email=norm_email, purpose="bind", code=code)
    except HTTPException:
        guard.wrong(address, guard_key)
        raise
    taken = await s.scalar(select(User.id).where(User.email == norm_email, User.id != user.id))
    if taken is not None:
        raise HTTPException(409, "Эта почта уже привязана к другому аккаунту")
    db_user = await s.get(User, user.id)
    if db_user is None:
        raise HTTPException(404, "Аккаунт не найден")
    old_email = db_user.email
    db_user.email = norm_email
    await s.commit()
    guard.right(guard_key)
    auth.invalidate_auth_cache(user_id=user.id)
    if old_email and old_email != norm_email:
        await _send_email_notice(
            old_email,
            "Почта HomeMusic изменена",
            f"Почта вашего аккаунта HomeMusic ({db_user.nd_username}) была изменена на другой адрес.\n\n"
            "Если это были не вы, срочно обратитесь к администратору сервера.\n",
        )
    return await security_status(s, db_user)


async def unbind_email(s: AsyncSession, user: User, current_password: str, address: str | None) -> SecurityStatus:
    _verify_current_password(
        address,
        user,
        current_password,
        missing_msg="Введите текущий пароль, чтобы отвязать почту",
    )
    db_user = await s.get(User, user.id)
    if db_user is None:
        raise HTTPException(404, "Аккаунт не найден")
    old_email = db_user.email
    db_user.email = None
    await s.commit()
    auth.invalidate_auth_cache(user_id=user.id)
    if old_email:
        await _send_email_notice(
            old_email,
            "Почта отвязана от HomeMusic",
            f"Эта почта больше не привязана к аккаунту HomeMusic ({db_user.nd_username}).\n",
        )
    return await security_status(s, db_user)


async def _set_navidrome_password(username: str, new_password: str) -> tuple[str, bool]:
    try:
        async with NavidromeAdmin() as nd:
            return await nd.set_password(username, new_password, broadcast=False)
    except HTTPException:
        raise
    except EXTERNAL_ERRORS as exc:
        raise HTTPException(502, "Сервер медиатеки временно недоступен — пароль не изменён") from exc


async def _rollback_navidrome_password(username: str, old_password: str) -> None:
    try:
        async with NavidromeAdmin() as nd:
            await nd.set_password(username, old_password, broadcast=False)
    except (HTTPException, *EXTERNAL_ERRORS) as exc:
        log.error("failed to roll back Navidrome password for %s after DB commit error: %r", username, exc)


async def commit_password_update(
    s: AsyncSession,
    user: User,
    new_password: str,
    *,
    revoke_sessions: bool,
    keep_token_hash: str | None,
    create_new_session: bool = False,
) -> tuple[str | None, str | None, str | None]:
    old_password = decrypt(user.nd_password_enc)
    canonical, is_admin_account = await _set_navidrome_password(user.nd_username, new_password)
    token: str | None = None
    try:
        user.nd_password_enc = encrypt(new_password)
        if revoke_sessions:
            conds = [Session.user_id == user.id]
            if keep_token_hash is not None:
                conds.append(Session.id != keep_token_hash)
            await s.execute(delete(Session).where(*conds))
        tg_acct = await linked_tg(s, user.id)
        email = user.email
        tg_id = tg_acct.telegram_id if tg_acct is not None else None
        if create_new_session:
            user.last_seen_at = utcnow()
            token = await auth.create_session(s, user.id)
        await s.commit()
    except (SQLAlchemyError, RuntimeError):
        await _rollback_navidrome_password(user.nd_username, old_password)
        raise
    NavidromeAdmin.broadcast_password_changed(canonical, is_admin_account=is_admin_account)
    return email, tg_id, token


async def change_password(
    s: AsyncSession,
    user: User,
    current_password: str,
    new_password: str,
    *,
    revoke_others: bool,
    current_token: str | None,
    address: str | None,
) -> SecurityStatus:
    if len(new_password) < accounts.MIN_PASSWORD:
        raise HTTPException(400, f"Пароль — не короче {accounts.MIN_PASSWORD} символов")
    _verify_current_password(
        address,
        user,
        current_password,
        missing_msg="Введите текущий пароль",
    )
    db_user = await s.get(User, user.id)
    if db_user is None:
        raise HTTPException(404, "Аккаунт не найден")
    keep_hash = hash_token(current_token) if (revoke_others and current_token) else None
    email, tg_id, _ = await commit_password_update(
        s,
        db_user,
        new_password,
        revoke_sessions=revoke_others,
        keep_token_hash=keep_hash,
    )
    auth.invalidate_auth_cache(user_id=user.id)
    guard.right(db_user.nd_username)
    await notify_password_changed(db_user.nd_username, email, tg_id)
    return await security_status(s, db_user)


async def start_telegram_login(
    s: AsyncSession,
    user_agent: str,
    address: str | None,
) -> TelegramLoginStartResult:
    guard.check_address(address, "tg_login_start")
    guard.wrong_address(address, "tg_login_start")
    bot_info = await get_telegram_bot_info()
    if bot_info is None:
        raise HTTPException(409, "Вход через Telegram не настроен на сервере")
    _, bot_username = bot_info
    now = utcnow()
    await s.execute(delete(AuthChallenge).where(AuthChallenge.kind == "tg_login", AuthChallenge.expires_at < now))
    bot_code = "login_" + secrets.token_urlsafe(24)
    challenge_id = hashlib.sha256(bot_code.encode("utf-8")).hexdigest()
    poll_token = secrets.token_urlsafe(32)
    poll_hash = hashlib.sha256(poll_token.encode("utf-8")).hexdigest()
    s.add(
        AuthChallenge(
            id=challenge_id,
            kind="tg_login",
            user_id=None,
            rp_id=poll_hash,
            created_at=now,
            expires_at=now + timedelta(seconds=TG_LOGIN_TTL_S),
            payload={
                "poll_hash": poll_hash,
                "status": "pending",
                "device": device_label_from_ua(user_agent),
            },
        )
    )
    await s.commit()
    return TelegramLoginStartResult(
        poll_token=poll_token,
        start_url=f"https://t.me/{bot_username}?start={bot_code}",
        bot_username=bot_username,
        expires_in=TG_LOGIN_TTL_S,
    )


async def poll_telegram_login(
    s: AsyncSession,
    poll_token: str,
    request: Request | None = None,
) -> tuple[TelegramLoginStatus, User | None, str | None]:
    poll_hash = hashlib.sha256(poll_token.strip().encode("utf-8")).hexdigest()
    row = await s.scalar(
        select(AuthChallenge).where(AuthChallenge.kind == "tg_login", AuthChallenge.rp_id == poll_hash)
    )
    if row is None or row.expires_at < utcnow():
        return "expired", None, None
    status = str((row.payload or {}).get("status") or "pending")
    if status == "rejected":
        await s.delete(row)
        await s.commit()
        return "rejected", None, None
    if status != "approved" or row.user_id is None:
        return "pending", None, None
    consumed_uid = await s.scalar(
        delete(AuthChallenge)
        .where(
            AuthChallenge.id == row.id,
            AuthChallenge.kind == "tg_login",
            func.coalesce(AuthChallenge.payload["status"].astext, "") == "approved",
        )
        .returning(AuthChallenge.user_id)
    )
    if consumed_uid is None:
        return "expired", None, None
    user = await s.get(User, consumed_uid)
    if user is None:
        await s.commit()
        return "expired", None, None
    user.last_seen_at = utcnow()
    token = await auth.create_session(s, user.id, request=request)
    await s.commit()
    return "approved", user, token


def _extract_qr_code(raw: str) -> str:
    cleaned = raw.strip()
    if _QR_CODE_RE.match(cleaned):
        return cleaned
    parts = urlsplit(cleaned)
    for query_src in (parts.query, urlsplit(parts.fragment).query):
        for candidate in parse_qs(query_src).get("qr", []):
            cand = candidate.strip()
            if _QR_CODE_RE.match(cand):
                return cand
    return ""


def _build_qr_url(qr_code: str) -> str:
    pub = links.public_origin()
    if pub:
        return f"{pub}/#/settings/security?qr={qr_code}"
    return f"/#/settings/security?qr={qr_code}"


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


async def start_qr_login(
    s: AsyncSession,
    request: Request | None,
    address: str | None,
) -> QrLoginStartResult:
    guard.check_address(address, "qr_login_start", limit=30)
    guard.wrong_address(address, "qr_login_start")
    now = utcnow()
    await s.execute(delete(AuthChallenge).where(AuthChallenge.kind == "qr_login", AuthChallenge.expires_at < now))
    qr_code = "qr_" + secrets.token_urlsafe(24)
    challenge_id = hashlib.sha256(qr_code.encode("utf-8")).hexdigest()
    poll_token = secrets.token_urlsafe(32)
    poll_hash = hashlib.sha256(poll_token.encode("utf-8")).hexdigest()
    meta = auth.describe_client_request(request)
    s.add(
        AuthChallenge(
            id=challenge_id,
            kind="qr_login",
            user_id=None,
            rp_id=poll_hash,
            created_at=now,
            expires_at=now + timedelta(seconds=QR_LOGIN_TTL_S),
            payload={
                "status": "pending",
                "poll_hash": poll_hash,
                "platform": meta.platform,
                "device_name": meta.device_name,
                "client_label": meta.client_label,
                "location_label": meta.location_label,
            },
        )
    )
    await s.commit()
    return QrLoginStartResult(
        poll_token=poll_token,
        qr_code=qr_code,
        qr_url=_build_qr_url(qr_code),
        expires_in=QR_LOGIN_TTL_S,
    )


async def poll_qr_login(
    s: AsyncSession,
    poll_token: str,
    request: Request | None = None,
    address: str | None = None,
) -> tuple[TelegramLoginStatus, User | None, str | None]:
    guard.check_address(address, "qr_login_poll", limit=360)
    cleaned = poll_token.strip()
    if len(cleaned) < 16 or len(cleaned) > 128:
        guard.wrong_address(address, "qr_login_poll")
        return "expired", None, None
    now = utcnow()
    poll_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
    row = await s.scalar(
        select(AuthChallenge).where(AuthChallenge.kind == "qr_login", AuthChallenge.rp_id == poll_hash)
    )
    if row is None or row.expires_at < now:
        guard.wrong_address(address, "qr_login_poll")
        return "expired", None, None
    payload = row.payload or {}
    stored_poll_hash = str(payload.get("poll_hash") or "")
    if not stored_poll_hash or not hmac.compare_digest(stored_poll_hash, poll_hash):
        guard.wrong_address(address, "qr_login_poll")
        return "expired", None, None
    status = str(payload.get("status") or "pending")
    if status == "rejected":
        deleted_id = await s.scalar(
            delete(AuthChallenge)
            .where(
                AuthChallenge.id == row.id,
                AuthChallenge.kind == "qr_login",
                func.coalesce(AuthChallenge.payload["status"].astext, "") == "rejected",
            )
            .returning(AuthChallenge.id)
        )
        await s.commit()
        return ("rejected" if deleted_id is not None else "expired"), None, None
    if status != "approved" or row.user_id is None:
        return "pending", None, None
    consumed_uid = await s.scalar(
        delete(AuthChallenge)
        .where(
            AuthChallenge.id == row.id,
            AuthChallenge.kind == "qr_login",
            AuthChallenge.expires_at >= now,
            func.coalesce(AuthChallenge.payload["status"].astext, "") == "approved",
        )
        .returning(AuthChallenge.user_id)
    )
    if consumed_uid is None:
        return "expired", None, None
    user = await s.get(User, consumed_uid)
    if user is None:
        await s.commit()
        return "expired", None, None
    user.last_seen_at = now
    token = await auth.create_session(s, user.id, request=request)
    await s.commit()
    return "approved", user, token


async def inspect_qr_login(
    s: AsyncSession,
    raw_code: str,
    *,
    user_id: int | None = None,
    address: str | None = None,
) -> QrLoginInspectResult:
    if user_id is not None:
        guard.check(address, f"qr_inspect:{user_id}")
    qr_code = _extract_qr_code(raw_code)
    if not qr_code:
        if user_id is not None:
            guard.wrong(address, f"qr_inspect:{user_id}")
        return QrLoginInspectResult(valid=False)
    challenge_id = hashlib.sha256(qr_code.encode("utf-8")).hexdigest()
    row = await s.scalar(
        select(AuthChallenge).where(AuthChallenge.id == challenge_id, AuthChallenge.kind == "qr_login")
    )
    if row is None or row.expires_at < utcnow():
        if user_id is not None:
            guard.wrong(address, f"qr_inspect:{user_id}")
        return QrLoginInspectResult(valid=False)
    payload = row.payload or {}
    if str(payload.get("status") or "pending") != "pending":
        return QrLoginInspectResult(valid=False)
    return QrLoginInspectResult(
        valid=True,
        device_name=_str_or_none(payload.get("device_name")) or "Браузер",
        client_label=_str_or_none(payload.get("client_label")),
        location_label=_str_or_none(payload.get("location_label")),
        expires_at=row.expires_at,
    )


async def approve_qr_login(
    s: AsyncSession,
    user: User,
    raw_code: str,
    approve: bool,
    *,
    address: str | None = None,
) -> Literal["approved", "rejected"]:
    guard_key = f"qr_approve:{user.id}"
    guard.check(address, guard_key)
    qr_code = _extract_qr_code(raw_code)
    if not qr_code:
        guard.wrong(address, guard_key)
        raise HTTPException(400, "Некорректный QR-код входа")
    challenge_id = hashlib.sha256(qr_code.encode("utf-8")).hexdigest()
    chal = (
        await s.execute(
            select(AuthChallenge)
            .where(AuthChallenge.id == challenge_id, AuthChallenge.kind == "qr_login")
            .with_for_update()
        )
    ).scalar_one_or_none()
    if chal is None or chal.expires_at < utcnow():
        guard.wrong(address, guard_key)
        raise HTTPException(404, "QR-код устарел — обновите его на другом устройстве")
    payload = dict(chal.payload or {})
    if str(payload.get("status") or "pending") != "pending":
        raise HTTPException(409, "Этот QR-код уже использован")
    next_status: Literal["approved", "rejected"] = "approved" if approve else "rejected"
    chal.user_id = user.id
    payload["status"] = next_status
    chal.payload = payload
    await s.commit()
    return next_status


async def revoke_other_sessions(s: AsyncSession, user_id: int, current_token: str | None) -> tuple[int, int]:
    conds = [Session.user_id == user_id]
    if current_token:
        conds.append(Session.id != hash_token(current_token))
    revoked = len((await s.scalars(delete(Session).where(*conds).returning(Session.id))).all())
    await s.commit()
    auth.invalidate_auth_cache(user_id=user_id)
    return revoked, await _active_sessions_count(s, user_id)


async def admin_reset_password(
    s: AsyncSession,
    user_id: int,
    new_password: str | None,
    *,
    actor_id: int | None = None,
) -> str:
    if actor_id is not None and actor_id == user_id:
        raise HTTPException(400, "Смените собственный пароль в разделе «Безопасность»")
    user = await s.get(User, user_id)
    if user is None:
        raise HTTPException(404, "Нет такого пользователя")
    password = new_password if new_password is not None else generate_temp_password(10)
    if len(password) < accounts.MIN_PASSWORD:
        raise HTTPException(400, f"Пароль — не короче {accounts.MIN_PASSWORD} символов")
    email, tg_id, _ = await commit_password_update(
        s,
        user,
        password,
        revoke_sessions=True,
        keep_token_hash=None,
    )
    auth.invalidate_auth_cache(user_id=user.id)
    guard.right(user.nd_username)
    await notify_password_changed(user.nd_username, email, tg_id)
    return password
