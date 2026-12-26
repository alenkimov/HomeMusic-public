"""Login with Navidrome credentials (FR-1), cookie sessions, per-user Navidrome clients."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from http.cookies import SimpleCookie

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import case, delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.library.navidrome import AuthError, NavidromeClient
from app.models.accounts import ND_USERNAME_KEY, Session, User
from app.models.base import utcnow
from app.permissions import PermKey, effective_role, has_any_perm, has_perm
from app.security import decrypt, encrypt, hash_token, new_token

COOKIE = "hm_session"
ACCOUNT_HEADER = "X-HomeMusic-Account"
SEEN_EVERY = timedelta(minutes=2)  # how often a request refreshes User.last_seen_at (online status & admin list)
RENEW_EVERY = timedelta(days=1)  # sliding 365-day renewal cadence (keeps active devices signed in without write churn)


def is_https(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return proto == "https"


def build_session_cookie_header(token: str, *, secure: bool) -> bytes:
    jar = SimpleCookie()
    jar[COOKIE] = token
    morsel = jar[COOKIE]
    morsel["max-age"] = str(get_settings().session_days * 86400)
    morsel["path"] = "/"
    morsel["httponly"] = True
    morsel["samesite"] = "lax"
    if secure:
        morsel["secure"] = True
    return morsel.OutputString().encode("latin-1")


async def create_session(s: AsyncSession, user_id: int) -> str:
    """Issue a fresh 365-day persistent cookie session for `user_id` and prune expired rows."""
    now = utcnow()
    token, token_hash = new_token()
    s.add(Session(id=token_hash, user_id=user_id, expires_at=now + timedelta(days=get_settings().session_days)))
    await s.execute(delete(Session).where(Session.expires_at < now))
    return token


async def login(s: AsyncSession, username: str, password: str) -> tuple[User, str]:
    """Check the credentials against Navidrome (ping), upsert the user, create a session. Returns (user, token)."""
    nd = NavidromeClient(username, password)
    try:
        await nd.ping()
        info = await nd.get_user()
    except AuthError as e:
        raise HTTPException(401, "Неверный логин или пароль") from e
    finally:
        await nd.aclose()

    canonical = info.get("username")
    password_enc = encrypt(password)
    is_admin, now = bool(info.get("adminRole")), utcnow()
    statement = insert(User).values(
        nd_username=canonical or username,
        nd_password_enc=password_enc,
        is_admin=is_admin,
        role="admin" if is_admin else "user",
        last_seen_at=now,
    )
    # Preserve Hub-assigned admin/moderator roles on login; promote if Navidrome grants adminRole.
    user = (await s.scalars(statement.on_conflict_do_update(
        index_elements=[ND_USERNAME_KEY],
        set_={
            "nd_username": canonical or User.nd_username,
            "nd_password_enc": password_enc,
            "is_admin": case((User.role == "admin", True), else_=is_admin),
            "role": case((User.role == "admin", "admin"), else_="admin" if is_admin else User.role),
            "last_seen_at": now,
        },
    ).returning(User), execution_options={"populate_existing": True})).one()

    token = await create_session(s, user.id)
    return user, token


def set_session_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=get_settings().session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=is_https(request),
        path="/",
    )


async def logout(s: AsyncSession, request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE)
    if token:
        if expected := request.headers.get(ACCOUNT_HEADER):
            session = await s.get(Session, hash_token(token))
            if session is not None and expected != str(session.user_id):
                raise HTTPException(401, "Аккаунт изменился")
        await s.execute(delete(Session).where(Session.id == hash_token(token)))
    response.delete_cookie(COOKIE, path="/")


async def current_user(request: Request, s: AsyncSession = Depends(get_session, scope="function")) -> User:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Требуется вход")
    sess = await s.get(Session, hash_token(token))
    if sess is None or sess.expires_at < utcnow():
        raise HTTPException(401, "Сессия истекла, войдите снова")
    expected = request.headers.get(ACCOUNT_HEADER)
    if expected is not None and expected != str(sess.user_id):
        raise HTTPException(401, "Аккаунт изменился")
    user = await s.get(User, sess.user_id)
    if user is None:
        raise HTTPException(401, "Требуется вход")
    now = utcnow()
    if user.last_seen_at is None or now - user.last_seen_at > SEEN_EVERY:
        user.last_seen_at = now
    target_ttl = timedelta(days=get_settings().session_days)
    if sess.expires_at - now < target_ttl - RENEW_EVERY:
        sess.expires_at = now + target_ttl
        request.state.renew_session_token = token
        request.state.renew_session_secure = is_https(request)
    # Provider resolution may take minutes and itself needs DB connections. Release the
    # authentication transaction before entering the endpoint, retaining the loaded user
    # in the shared session (expire_on_commit=False) for subsequent account updates.
    await s.commit()
    return user


async def admin_user(user: User = Depends(current_user)) -> User:
    if effective_role(user) != "admin":
        raise HTTPException(403, "Только для администратора")
    return user


def require_perm(*perms: PermKey) -> Callable[..., object]:
    """Require the user to be an admin or a moderator with ANY of the listed permissions."""

    async def _dep(user: User = Depends(current_user)) -> User:
        if has_any_perm(user, *perms):
            return user
        raise HTTPException(403, "Недостаточно прав для этого действия")

    return _dep


def ensure_perm(user: User, *perms: PermKey, detail: str = "Недостаточно прав для этого действия") -> None:
    if not has_any_perm(user, *perms):
        raise HTTPException(403, detail)


def require_staff(user: User = Depends(current_user)) -> User:
    """Require admin or moderator with at least one permission."""
    role = effective_role(user)
    if role == "admin" or (role == "moderator" and bool(user.permissions)):
        return user
    raise HTTPException(403, "Доступно только модераторам и администратору")


__all__ = [
    "ACCOUNT_HEADER",
    "COOKIE",
    "admin_user",
    "build_session_cookie_header",
    "create_session",
    "current_user",
    "ensure_perm",
    "has_perm",
    "is_https",
    "login",
    "logout",
    "require_perm",
    "require_staff",
    "set_session_cookie",
    "user_navidrome",
]


def user_navidrome(user: User) -> NavidromeClient:
    """Navidrome client acting as this user (their playlists and stars)."""
    return NavidromeClient(user.nd_username, decrypt(user.nd_password_enc))
