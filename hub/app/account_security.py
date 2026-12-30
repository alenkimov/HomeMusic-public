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

import httpx
from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts, auth, guard, mailer, net
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.library.navidrome import NavidromeAdmin
from app.models.accounts import (
    ND_USERNAME_KEY,
    AuthChallenge,
    EmailCode,
    EmailCodePurpose,
    Session,
    User,
    UserPasskey,
    nd_username_key,
)
from app.models.base import utcnow
from app.models.integrations import TelegramAccount
from app.security import decrypt, encrypt, hash_token

log = logging.getLogger(__name__)

RecoveryChannel = Literal["email", "telegram"]
ForgotChannel = Literal["auto", "email", "telegram"]
ForgotSentTo = Literal["email", "telegram", "none"]
TelegramLoginStatus = Literal["pending", "approved", "rejected", "expired"]

TG_LOGIN_TTL_S = 300
TG_RESET_TTL = timedelta(minutes=15)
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
class ForgotResult:
    sent_to: ForgotSentTo
    masked_target: str | None
    available_channels: list[RecoveryChannel]
    resend_in: int


@dataclass(frozen=True, slots=True)
class TelegramLoginStartResult:
    poll_token: str
    start_url: str
    bot_username: str
    expires_in: int


def clear_telegram_bot_cache() -> None:
    _bot_info_cache.clear()


def _bot_token() -> str:
    return get_settings().telegram_bot_token.strip()


async def get_telegram_bot_info() -> tuple[str, str] | None:
    """Resolve and cache `(bot_id, bot_username)` via Telegram Bot HTTP API without importing `aiogram`."""
    token = _bot_token()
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
    token = _bot_token()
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


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    if not domain:
        return "***"
    return f"{local[:1]}***@{domain}"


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


def _reset_code_hash(user_id: int, code: str) -> str:
    key = get_settings().hub_secret_key.encode()
    return hmac.new(key, f"tg_reset:{user_id}:{code}".encode(), hashlib.sha256).hexdigest()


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


async def _active_sessions_count(s: AsyncSession, user_id: int) -> int:
    count = await s.scalar(
        select(func.count(Session.id)).where(Session.user_id == user_id, Session.expires_at >= utcnow())
    )
    return int(count or 0)


async def _linked_tg(s: AsyncSession, user_id: int) -> TelegramAccount | None:
    return await s.scalar(
        select(TelegramAccount).where(
            TelegramAccount.user_id == user_id,
            TelegramAccount.telegram_id.is_not(None),
        )
    )


async def security_status(s: AsyncSession, user: User) -> SecurityStatus:
    db_user = await s.get(User, user.id) or user
    tg_configured = bool(_bot_token())
    tg_acct = await _linked_tg(s, db_user.id)
    bot_info = await get_telegram_bot_info() if tg_configured else None
    passkeys_count = int(
        await s.scalar(select(func.count(UserPasskey.id)).where(UserPasskey.user_id == db_user.id)) or 0
    )
    sessions_count = await _active_sessions_count(s, db_user.id)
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


async def _check_email_limits(s: AsyncSession, email: str, now: datetime) -> None:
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


async def _notify_password_changed(username: str, email: str | None, telegram_id: str | None) -> None:
    if email:
        await _send_email_notice(
            email,
            "Пароль HomeMusic изменён",
            f"Пароль вашего аккаунта HomeMusic ({username}) был изменён.\n\n"
            "Если это были не вы, срочно обратитесь к администратору сервера.\n",
        )
    if telegram_id and _bot_token():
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
        await _check_email_limits(s, norm_email, now)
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


async def _consume_user_email_code(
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
        await _consume_user_email_code(s, user_id=user.id, email=norm_email, purpose="bind", code=code)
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


async def _commit_password_update(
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
        tg_acct = await _linked_tg(s, user.id)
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
    email, tg_id, _ = await _commit_password_update(
        s,
        db_user,
        new_password,
        revoke_sessions=revoke_others,
        keep_token_hash=keep_hash,
    )
    auth.invalidate_auth_cache(user_id=user.id)
    guard.right(db_user.nd_username)
    await _notify_password_changed(db_user.nd_username, email, tg_id)
    return await security_status(s, db_user)


async def _issue_email_reset(s: AsyncSession, user: User, now: datetime) -> tuple[int, str, str]:
    assert user.email is not None
    settings = get_settings()
    await _check_email_limits(s, user.email, now)
    await s.execute(
        update(EmailCode)
        .where(
            EmailCode.email == user.email,
            EmailCode.purpose == "reset",
            EmailCode.user_id == user.id,
            EmailCode.used_at.is_(None),
        )
        .values(used_at=now)
    )
    code = f"{secrets.randbelow(10**6):06d}"
    row = EmailCode(
        email=user.email,
        purpose="reset",
        user_id=user.id,
        code_hash=accounts._code_hash(user.email, code, "reset"),
        expires_at=now + timedelta(minutes=settings.email_code_minutes),
    )
    s.add(row)
    await s.flush()
    return row.id, user.email, code


async def _issue_tg_reset(s: AsyncSession, user: User, now: datetime) -> tuple[str, str]:
    await s.execute(
        delete(AuthChallenge).where(
            AuthChallenge.kind == "tg_reset",
            AuthChallenge.created_at < now - timedelta(hours=1),
        )
    )
    recent = list(
        (
            await s.scalars(
                select(AuthChallenge)
                .where(
                    AuthChallenge.kind == "tg_reset",
                    AuthChallenge.user_id == user.id,
                    AuthChallenge.created_at >= now - timedelta(hours=1),
                )
            )
        ).all()
    )
    if recent:
        latest = max(r.created_at for r in recent)
        if (wait := accounts.EMAIL_RESEND_S - int((now - latest).total_seconds())) > 0:
            raise HTTPException(429, f"Код уже отправлен. Новый можно запросить через {wait} с")
    if len(recent) >= accounts.EMAIL_HOURLY:
        raise HTTPException(429, "Слишком много кодов за час. Попробуйте позже")
    for prior in recent:
        if not prior.payload.get("used"):
            prior.payload = {**prior.payload, "used": True}
    code = f"{secrets.randbelow(10**6):06d}"
    challenge_id = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
    s.add(
        AuthChallenge(
            id=challenge_id,
            kind="tg_reset",
            user_id=user.id,
            created_at=now,
            expires_at=now + TG_RESET_TTL,
            payload={
                "code_hash": _reset_code_hash(user.id, code),
                "attempts": 0,
                "used": False,
                "created_ts": now.timestamp(),
            },
        )
    )
    await s.flush()
    return challenge_id, code


async def forgot_password(identifier: str, channel: ForgotChannel, address: str | None) -> ForgotResult:
    ident = identifier.strip()
    if not ident:
        raise HTTPException(400, "Введите логин или почту")
    guard.check_address(address, "forgot_password")
    guard.wrong_address(address, "forgot_password")
    is_email = "@" in ident
    now = utcnow()
    email_row_id: int | None = None
    tg_challenge_id: str | None = None
    target_email: str | None = None
    target_tg_id: str | None = None
    username = ""
    code = ""
    available: list[RecoveryChannel] = []
    chosen: RecoveryChannel = "email"

    async with session_scope() as s:
        if is_email:
            norm_email = accounts.normalize_email(ident)
            user = await s.scalar(select(User).where(User.email == norm_email))
            if user is None:
                if not mailer.configured():
                    raise HTTPException(400, "Отправка писем на сервере ещё не настроена администратором")
                return ForgotResult(
                    sent_to="email",
                    masked_target=mask_email(norm_email),
                    available_channels=["email"],
                    resend_in=accounts.EMAIL_RESEND_S,
                )
        else:
            user = await s.scalar(select(User).where(ND_USERNAME_KEY == nd_username_key(ident)))
            if user is None:
                raise HTTPException(
                    400,
                    "К этому аккаунту не привязаны ни Telegram, ни почта. Попросите администратора сбросить пароль.",
                )

        tg_acct = await _linked_tg(s, user.id)
        if tg_acct is not None and tg_acct.telegram_id and _bot_token():
            available.append("telegram")
        if user.email and mailer.configured():
            available.append("email")
        if not available:
            raise HTTPException(
                400,
                "К этому аккаунту не привязаны ни Telegram, ни почта. Попросите администратора сбросить пароль.",
            )

        if channel == "auto":
            chosen = "telegram" if "telegram" in available else "email"
        elif channel in available:
            chosen = channel
        else:
            raise HTTPException(400, "Выбранный способ восстановления недоступен для этого аккаунта")

        username = user.nd_username
        if chosen == "email":
            email_row_id, target_email, code = await _issue_email_reset(s, user, now)
        else:
            assert tg_acct is not None and tg_acct.telegram_id is not None
            target_tg_id = tg_acct.telegram_id
            tg_challenge_id, code = await _issue_tg_reset(s, user, now)

    if chosen == "email":
        assert target_email is not None and email_row_id is not None
        minutes = get_settings().email_code_minutes
        text = (
            f"Код для сброса пароля HomeMusic ({username}): {code}\n\n"
            f"Код действует {minutes} минут. Никому его не сообщайте.\n"
            "Если вы не запрашивали сброс пароля, просто проигнорируйте это письмо.\n"
        )
        try:
            await mailer.send(target_email, f"Сброс пароля HomeMusic: {code}", text)
        except mailer.MailError as exc:
            async with session_scope() as s:
                await s.execute(delete(EmailCode).where(EmailCode.id == email_row_id))
            raise HTTPException(502, "Не удалось отправить письмо. Попробуйте позже") from exc
        return ForgotResult(
            sent_to="email",
            masked_target=mask_email(target_email),
            available_channels=available,
            resend_in=accounts.EMAIL_RESEND_S,
        )

    assert target_tg_id is not None and tg_challenge_id is not None
    ok = await send_telegram_security_dm(
        target_tg_id,
        f"Код для сброса пароля HomeMusic ({username}): {code}\n\n"
        "Код действует 15 минут. Никому его не сообщайте.",
    )
    if not ok:
        async with session_scope() as s:
            await s.execute(delete(AuthChallenge).where(AuthChallenge.id == tg_challenge_id))
        raise HTTPException(502, "Не удалось отправить код в Telegram. Проверьте, что бот не заблокирован.")
    return ForgotResult(
        sent_to="telegram",
        masked_target="привязанный чат Telegram",
        available_channels=available,
        resend_in=accounts.EMAIL_RESEND_S,
    )


async def _consume_tg_reset_code(s: AsyncSession, user_id: int, code: str) -> bool:
    row = await s.scalar(
        select(AuthChallenge)
        .where(
            AuthChallenge.kind == "tg_reset",
            AuthChallenge.user_id == user_id,
            func.coalesce(AuthChallenge.payload["used"].astext, "false") != "true",
        )
        .order_by(AuthChallenge.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if row is None or row.expires_at < utcnow():
        return False
    digits = re.sub(r"\D", "", code)
    expected_hash = str(row.payload.get("code_hash") or "")
    if not hmac.compare_digest(expected_hash, _reset_code_hash(user_id, digits)):
        raw_attempts = row.payload.get("attempts", 0)
        attempts = raw_attempts if isinstance(raw_attempts, int) and not isinstance(raw_attempts, bool) else 0
        left = accounts.EMAIL_ATTEMPTS - attempts - 1
        # Update on the same session that holds the FOR UPDATE lock to avoid self-deadlock.
        row.payload = {**row.payload, "attempts": attempts + 1, "used": left <= 0}
        await s.commit()
        detail = f"Неверный код: осталось попыток — {left}" if left > 0 else "Неверный код. Запросите новый код"
        raise HTTPException(400, detail)
    row.payload = {**row.payload, "used": True}
    await s.flush()
    return True


async def reset_password(
    s: AsyncSession,
    identifier: str,
    channel: RecoveryChannel,
    code: str,
    new_password: str,
    address: str | None,
) -> tuple[User, str]:
    if len(new_password) < accounts.MIN_PASSWORD:
        raise HTTPException(400, f"Пароль — не короче {accounts.MIN_PASSWORD} символов")
    ident = identifier.strip()
    guard.check_address(address, "reset_password")
    if "@" in ident:
        user = await s.scalar(select(User).where(User.email == accounts.normalize_email(ident)))
    else:
        user = await s.scalar(select(User).where(ND_USERNAME_KEY == nd_username_key(ident)))
    if user is None:
        guard.wrong_address(address, "reset_password")
        raise HTTPException(400, "Код устарел или неверный: запросите новый")

    user_guard_key = f"reset_user:{user.id}"
    guard.check(address, user_guard_key)
    try:
        if channel == "email":
            if not user.email:
                raise HTTPException(400, "Код устарел или неверный: запросите новый")
            await _consume_user_email_code(s, user_id=user.id, email=user.email, purpose="reset", code=code)
        else:
            if not await _consume_tg_reset_code(s, user.id, code):
                raise HTTPException(400, "Код устарел или неверный: запросите новый")
    except HTTPException:
        guard.wrong_address(address, "reset_password")
        guard.wrong(address, user_guard_key)
        raise

    email, tg_id, token = await _commit_password_update(
        s,
        user,
        new_password,
        revoke_sessions=True,
        keep_token_hash=None,
        create_new_session=True,
    )
    assert token is not None
    auth.invalidate_auth_cache(user_id=user.id)
    guard.right(user.nd_username)
    guard.right(user_guard_key)
    await _notify_password_changed(user.nd_username, email, tg_id)
    return user, token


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
    token = await auth.create_session(s, user.id)
    await s.commit()
    return "approved", user, token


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
    email, tg_id, _ = await _commit_password_update(
        s,
        user,
        password,
        revoke_sessions=True,
        keep_token_hash=None,
    )
    auth.invalidate_auth_cache(user_id=user.id)
    guard.right(user.nd_username)
    await _notify_password_changed(user.nd_username, email, tg_id)
    return password
