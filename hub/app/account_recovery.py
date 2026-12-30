"""Password recovery flow via email OTP or linked Telegram bot DM."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import account_security, accounts, auth, guard, mailer
from app.config import get_settings
from app.db import session_scope
from app.models.accounts import ND_USERNAME_KEY, AuthChallenge, EmailCode, User, nd_username_key
from app.models.base import utcnow

RecoveryChannel = Literal["email", "telegram"]
ForgotChannel = Literal["auto", "email", "telegram"]
ForgotSentTo = Literal["email", "telegram", "none"]

TG_RESET_TTL = timedelta(minutes=15)


@dataclass(frozen=True, slots=True)
class ForgotResult:
    sent_to: ForgotSentTo
    masked_target: str | None
    available_channels: list[RecoveryChannel]
    resend_in: int


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    if not domain:
        return "***"
    return f"{local[:1]}***@{domain}"


def _reset_code_hash(user_id: int, code: str) -> str:
    key = get_settings().hub_secret_key.encode()
    return hmac.new(key, f"tg_reset:{user_id}:{code}".encode(), hashlib.sha256).hexdigest()


async def _issue_email_reset(s: AsyncSession, user: User, now: datetime) -> tuple[int, str, str]:
    if user.email is None:
        raise RuntimeError("missing user.email for email reset")
    settings = get_settings()
    await account_security.check_email_limits(s, user.email, now)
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
                select(AuthChallenge).where(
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

        tg_acct = await account_security.linked_tg(s, user.id)
        if tg_acct is not None and tg_acct.telegram_id and account_security.bot_token():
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
            if tg_acct is None or tg_acct.telegram_id is None:
                raise RuntimeError("missing telegram link for telegram reset")
            target_tg_id = tg_acct.telegram_id
            tg_challenge_id, code = await _issue_tg_reset(s, user, now)

    if chosen == "email":
        if target_email is None or email_row_id is None:
            raise RuntimeError("missing email reset target")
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

    if target_tg_id is None or tg_challenge_id is None:
        raise RuntimeError("missing telegram reset target")
    ok = await account_security.send_telegram_security_dm(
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
            await account_security.consume_user_email_code(
                s, user_id=user.id, email=user.email, purpose="reset", code=code
            )
        else:
            if not await _consume_tg_reset_code(s, user.id, code):
                raise HTTPException(400, "Код устарел или неверный: запросите новый")
    except HTTPException:
        guard.wrong_address(address, "reset_password")
        guard.wrong(address, user_guard_key)
        raise

    email, tg_id, token = await account_security.commit_password_update(
        s,
        user,
        new_password,
        revoke_sessions=True,
        keep_token_hash=None,
        create_new_session=True,
    )
    if token is None:
        raise RuntimeError("expected session token after password reset")
    auth.invalidate_auth_cache(user_id=user.id)
    guard.right(user.nd_username)
    guard.right(user_guard_key)
    await account_security.notify_password_changed(user.nd_username, email, tg_id)
    return user, token
