"""Login with Navidrome credentials (FR-1), cookie sessions, per-user Navidrome clients."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.cookies import SimpleCookie

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import case, delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import relay
from app.config import get_settings
from app.db import get_session
from app.library.navidrome import AuthError, NavidromeClient
from app.models.accounts import ND_USERNAME_KEY, Session, User, UserRole
from app.models.base import utcnow
from app.permissions import PermKey, effective_role, has_any_perm, has_perm
from app.security import decrypt, encrypt, hash_token, new_token

COOKIE = "hm_session"
ACCOUNT_HEADER = "X-HomeMusic-Account"
SEEN_EVERY = timedelta(minutes=2)  # how often a request refreshes User.last_seen_at (online status & admin list)
RENEW_EVERY = timedelta(days=1)  # sliding 365-day renewal cadence (keeps active devices signed in without write churn)
SESSION_CACHE_TTL_S = 60.0
SESSION_CACHE_MAX = 2048


@dataclass(frozen=True, slots=True)
class _UserSnapshot:
    id: int
    nd_username: str
    nd_password_enc: str
    is_admin: bool
    role: UserRole
    permissions: tuple[str, ...]
    quota_tracks: int | None
    quota_download_gb: float | None
    quota_upload_gb: float | None
    quota_upload_files: int | None
    quota_tg_share_tracks: int | None
    created_at: datetime
    email: str | None
    last_seen_at: datetime | None
    tg_with_lyrics: bool
    bio: str | None
    avatar_key: str | None
    banner_key: str | None
    show_stats: bool
    show_playlists: bool
    show_online: bool


@dataclass(slots=True)
class _CachedSession:
    user_id: int
    session_expires_at: datetime
    cached_at_mono: float
    user: _UserSnapshot


_session_cache: OrderedDict[str, _CachedSession] = OrderedDict()


def _snapshot_user(user: User) -> _UserSnapshot:
    return _UserSnapshot(
        id=user.id,
        nd_username=user.nd_username,
        nd_password_enc=user.nd_password_enc,
        is_admin=user.is_admin,
        role=user.role,
        permissions=tuple(user.permissions or ()),
        quota_tracks=user.quota_tracks,
        quota_download_gb=user.quota_download_gb,
        quota_upload_gb=user.quota_upload_gb,
        quota_upload_files=user.quota_upload_files,
        quota_tg_share_tracks=user.quota_tg_share_tracks,
        created_at=user.created_at,
        email=user.email,
        last_seen_at=user.last_seen_at,
        tg_with_lyrics=user.tg_with_lyrics,
        bio=user.bio,
        avatar_key=user.avatar_key,
        banner_key=user.banner_key,
        show_stats=user.show_stats,
        show_playlists=user.show_playlists,
        show_online=user.show_online,
    )


def _user_from_snapshot(snap: _UserSnapshot) -> User:
    return User(
        id=snap.id,
        nd_username=snap.nd_username,
        nd_password_enc=snap.nd_password_enc,
        is_admin=snap.is_admin,
        role=snap.role,
        permissions=list(snap.permissions),
        quota_tracks=snap.quota_tracks,
        quota_download_gb=snap.quota_download_gb,
        quota_upload_gb=snap.quota_upload_gb,
        quota_upload_files=snap.quota_upload_files,
        quota_tg_share_tracks=snap.quota_tg_share_tracks,
        created_at=snap.created_at,
        email=snap.email,
        last_seen_at=snap.last_seen_at,
        tg_with_lyrics=snap.tg_with_lyrics,
        bio=snap.bio,
        avatar_key=snap.avatar_key,
        banner_key=snap.banner_key,
        show_stats=snap.show_stats,
        show_playlists=snap.show_playlists,
        show_online=snap.show_online,
    )


def _store_cached_session(token_hash: str, sess_expires_at: datetime, user: User, now_mono: float) -> None:
    if token_hash not in _session_cache and len(_session_cache) >= SESSION_CACHE_MAX:
        expired = [k for k, v in _session_cache.items() if now_mono - v.cached_at_mono >= SESSION_CACHE_TTL_S]
        for k in expired:
            _session_cache.pop(k, None)
        while len(_session_cache) >= SESSION_CACHE_MAX:
            _session_cache.popitem(last=False)
    _session_cache[token_hash] = _CachedSession(
        user_id=user.id,
        session_expires_at=sess_expires_at,
        cached_at_mono=now_mono,
        user=_snapshot_user(user),
    )
    _session_cache.move_to_end(token_hash)


def clear_auth_cache() -> None:
    _session_cache.clear()


def invalidate_auth_cache(
    *,
    user_id: int | None = None,
    token_hash: str | None = None,
    broadcast: bool = True,
) -> None:
    if token_hash is not None:
        _session_cache.pop(token_hash, None)
    if user_id is not None:
        for k in [key for key, entry in _session_cache.items() if entry.user_id == user_id]:
            _session_cache.pop(k, None)
    if user_id is None and token_hash is None:
        _session_cache.clear()
    if broadcast:
        relay.send("auth_invalidate", user_id=user_id, token_hash=token_hash)


@relay.on("auth_invalidate")
def _on_auth_invalidate(msg: dict[str, object]) -> None:
    raw_uid = msg.get("user_id")
    raw_th = msg.get("token_hash")
    uid = raw_uid if isinstance(raw_uid, int) and not isinstance(raw_uid, bool) else None
    th = raw_th if isinstance(raw_th, str) else None
    invalidate_auth_cache(user_id=uid, token_hash=th, broadcast=False)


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

    invalidate_auth_cache(user_id=user.id, broadcast=False)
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
        token_hash = hash_token(token)
        if expected := request.headers.get(ACCOUNT_HEADER):
            session = await s.get(Session, token_hash)
            if session is not None and expected != str(session.user_id):
                raise HTTPException(401, "Аккаунт изменился")
        await s.execute(delete(Session).where(Session.id == token_hash))
        invalidate_auth_cache(token_hash=token_hash)
    response.delete_cookie(COOKIE, path="/")


async def current_user(request: Request, s: AsyncSession = Depends(get_session, scope="function")) -> User:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Требуется вход")
    token_hash = hash_token(token)
    expected = request.headers.get(ACCOUNT_HEADER)
    now = utcnow()
    now_mono = time.monotonic()
    target_ttl = timedelta(days=get_settings().session_days)
    is_safe_read = request.method in ("GET", "HEAD")

    # Safe reads (including bursty audio Range requests) reuse a bounded 60s snapshot when no DB write is due.
    if is_safe_read:
        entry = _session_cache.get(token_hash)
        if entry is not None:
            fresh = now_mono - entry.cached_at_mono < SESSION_CACHE_TTL_S
            unexpired = entry.session_expires_at >= now
            seen_fresh = entry.user.last_seen_at is not None and now - entry.user.last_seen_at <= SEEN_EVERY
            renew_not_due = entry.session_expires_at - now >= target_ttl - RENEW_EVERY
            if fresh and unexpired and seen_fresh and renew_not_due:
                if expected is not None and expected != str(entry.user_id):
                    raise HTTPException(401, "Аккаунт изменился")
                _session_cache.move_to_end(token_hash)
                return _user_from_snapshot(entry.user)
            _session_cache.pop(token_hash, None)

    sess = await s.get(Session, token_hash)
    if sess is None or sess.expires_at < now:
        _session_cache.pop(token_hash, None)
        raise HTTPException(401, "Сессия истекла, войдите снова")
    if expected is not None and expected != str(sess.user_id):
        raise HTTPException(401, "Аккаунт изменился")
    user = await s.get(User, sess.user_id)
    if user is None:
        _session_cache.pop(token_hash, None)
        raise HTTPException(401, "Требуется вход")
    if user.last_seen_at is None or now - user.last_seen_at > SEEN_EVERY:
        user.last_seen_at = now
    if sess.expires_at - now < target_ttl - RENEW_EVERY:
        sess.expires_at = now + target_ttl
        request.state.renew_session_token = token
        request.state.renew_session_secure = is_https(request)
    # Provider resolution may take minutes and itself needs DB connections. Release the
    # authentication transaction before entering the endpoint, retaining the loaded user
    # in the shared session (expire_on_commit=False) for subsequent account updates.
    await s.commit()
    if is_safe_read:
        _store_cached_session(token_hash, sess.expires_at, user, now_mono)
    else:
        # Mutating endpoints may edit the attached User row directly; clear stale GET snapshots locally.
        invalidate_auth_cache(user_id=user.id, broadcast=False)
    return user


async def _fresh_rbac_user(user: User, s: AsyncSession) -> User:
    fresh = await s.get(User, user.id)
    if fresh is None:
        invalidate_auth_cache(user_id=user.id, broadcast=False)
        raise HTTPException(401, "Требуется вход")
    if (
        fresh.is_admin != user.is_admin
        or fresh.role != user.role
        or list(fresh.permissions or ()) != list(user.permissions or ())
    ):
        invalidate_auth_cache(user_id=user.id, broadcast=False)
    return fresh


async def admin_user(
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> User:
    fresh = await _fresh_rbac_user(user, s)
    if effective_role(fresh) != "admin":
        raise HTTPException(403, "Только для администратора")
    return fresh


def require_perm(*perms: PermKey) -> Callable[..., object]:
    """Require the user to be an admin or a moderator with ANY of the listed permissions."""

    async def _dep(
        user: User = Depends(current_user),
        s: AsyncSession = Depends(get_session, scope="function"),
    ) -> User:
        fresh = await _fresh_rbac_user(user, s)
        if has_any_perm(fresh, *perms):
            return fresh
        raise HTTPException(403, "Недостаточно прав для этого действия")

    return _dep


def ensure_perm(user: User, *perms: PermKey, detail: str = "Недостаточно прав для этого действия") -> None:
    if not has_any_perm(user, *perms):
        raise HTTPException(403, detail)


async def require_staff(
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> User:
    """Require admin or moderator with at least one permission."""
    fresh = await _fresh_rbac_user(user, s)
    role = effective_role(fresh)
    if role == "admin" or (role == "moderator" and bool(fresh.permissions)):
        return fresh
    raise HTTPException(403, "Доступно только модераторам и администратору")


__all__ = [
    "ACCOUNT_HEADER",
    "COOKIE",
    "admin_user",
    "build_session_cookie_header",
    "clear_auth_cache",
    "create_session",
    "current_user",
    "ensure_perm",
    "has_perm",
    "invalidate_auth_cache",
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
