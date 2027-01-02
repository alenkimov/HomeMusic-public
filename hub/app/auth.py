"""Login with Navidrome credentials (FR-1), cookie sessions, per-user Navidrome clients."""

from __future__ import annotations

import ipaddress
import re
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

from app import api_tokens, relay
from app.api_tokens import UserSnapshot, snapshot_user, user_from_snapshot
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
SESSION_CACHE_TTL_S = 60.0
SESSION_CACHE_MAX = 2048
_PAT_ALLOWED_PREFIXES = ("/api/listen", "/api/search", "/api/song-facts", "/api/ext/v1")
_PAT_BLOCKED_PREFIXES = ("/api/search/history",)


DEFAULT_SESSION_IDLE_DAYS = 90
MIN_SESSION_IDLE_DAYS = 7
_COUNTRY_NAMES_RU: dict[str, str] = {
    "RU": "Россия",
    "AE": "ОАЭ",
    "DE": "Германия",
    "NL": "Нидерланды",
    "US": "США",
    "GB": "Великобритания",
    "FR": "Франция",
    "FI": "Финляндия",
    "SE": "Швеция",
    "NO": "Норвегия",
    "DK": "Дания",
    "PL": "Польша",
    "BY": "Беларусь",
    "KZ": "Казахстан",
    "UA": "Украина",
    "GE": "Грузия",
    "AM": "Армения",
    "AZ": "Азербайджан",
    "UZ": "Узбекистан",
    "KG": "Киргизия",
    "MD": "Молдова",
    "TR": "Турция",
    "RS": "Сербия",
    "EE": "Эстония",
    "LV": "Латвия",
    "LT": "Литва",
    "CZ": "Чехия",
    "AT": "Австрия",
    "CH": "Швейцария",
    "ES": "Испания",
    "IT": "Италия",
    "PT": "Португалия",
    "CA": "Канада",
    "JP": "Япония",
    "KR": "Южная Корея",
    "SG": "Сингапур",
    "IL": "Израиль",
    "CY": "Кипр",
}
_ISO_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
_ANDROID_MODEL_RE = re.compile(r"android\s+[\d.]+;\s*([^;)]+?)(?:\s+build/|;|\))", re.IGNORECASE)
_VERSION_TOKEN_RE = re.compile(r"([0-9]+(?:\.[0-9]+){0,2})")
_NATIVE_IOS_RE = re.compile(r"homemusicios/([\w.\-]+)", re.IGNORECASE)
_NATIVE_ANDROID_RE = re.compile(r"homemusicandroid/([\w.\-]+)", re.IGNORECASE)
_NATIVE_DESKTOP_RE = re.compile(r"homemusicdesktop(?:/([\w.\-]+))?", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class SessionClientMeta:
    platform: str | None = None
    device_name: str | None = None
    client_label: str | None = None
    location_label: str | None = None


@dataclass(slots=True)
class _CachedSession:
    user_id: int
    session_expires_at: datetime
    session_last_seen_at: datetime
    has_device_meta: bool
    cached_at_mono: float
    user: UserSnapshot


_session_cache: OrderedDict[str, _CachedSession] = OrderedDict()


def _store_cached_session(
    token_hash: str,
    sess_expires_at: datetime,
    user: User,
    now_mono: float,
    *,
    sess_last_seen_at: datetime | None = None,
    has_device_meta: bool = True,
) -> None:
    if token_hash not in _session_cache and len(_session_cache) >= SESSION_CACHE_MAX:
        expired = [k for k, v in _session_cache.items() if now_mono - v.cached_at_mono >= SESSION_CACHE_TTL_S]
        for k in expired:
            _session_cache.pop(k, None)
        while len(_session_cache) >= SESSION_CACHE_MAX:
            _session_cache.popitem(last=False)
    _session_cache[token_hash] = _CachedSession(
        user_id=user.id,
        session_expires_at=sess_expires_at,
        session_last_seen_at=sess_last_seen_at or utcnow(),
        has_device_meta=has_device_meta,
        cached_at_mono=now_mono,
        user=snapshot_user(user),
    )
    _session_cache.move_to_end(token_hash)


def clear_auth_cache() -> None:
    _session_cache.clear()
    api_tokens.clear_cache()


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
    api_tokens.invalidate_cache(user_id=user_id, token_hash=token_hash)
    if broadcast:
        relay.send("auth_invalidate", user_id=user_id, token_hash=token_hash)


@relay.on("auth_invalidate")
def _on_auth_invalidate(msg: dict[str, object]) -> None:
    raw_uid = msg.get("user_id")
    raw_th = msg.get("token_hash")
    uid = raw_uid if isinstance(raw_uid, int) and not isinstance(raw_uid, bool) else None
    th = raw_th if isinstance(raw_th, str) else None
    invalidate_auth_cache(user_id=uid, token_hash=th, broadcast=False)


relay.on_reconnect(clear_auth_cache)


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


def session_idle_cutoff(now: datetime, idle_days: int | None) -> datetime:
    days = max(MIN_SESSION_IDLE_DAYS, idle_days or DEFAULT_SESSION_IDLE_DAYS)
    return now - timedelta(days=days)


def _match_major_version(pattern: str, ua: str) -> str | None:
    m = re.search(pattern, ua, re.IGNORECASE)
    if not m:
        return None
    ver = _VERSION_TOKEN_RE.match(m.group(1))
    return ver.group(1).split(".")[0] if ver else None


def _extract_android_model(ua: str) -> str | None:
    m = _ANDROID_MODEL_RE.search(ua)
    if not m:
        return None
    model = re.sub(r"\s+", " ", m.group(1)).strip(" -_;")
    if not model or model.lower() in {"k", "wv", "mobile", "linux", "u"}:
        return None
    return model[:100]


def _detect_browser_label(ua: str) -> str:
    checks: tuple[tuple[str, str], ...] = (
        (r"yabrowser/([\d.]+)", "Яндекс Браузер"),
        (r"(?:edg|edga|edgios)/([\d.]+)", "Edge"),
        (r"(?:opr|opera)/([\d.]+)", "Opera"),
        (r"(?:firefox|fxios)/([\d.]+)", "Firefox"),
        (r"(?:chrome|crios)/([\d.]+)", "Chrome"),
    )
    for pattern, label in checks:
        if (ver := _match_major_version(pattern, ua)) is not None:
            return f"{label} {ver}"
    if "safari/" in ua.lower():
        if (ver := _match_major_version(r"version/([\d.]+)", ua)) is not None:
            return f"Safari {ver}"
        return "Safari"
    return "Веб-браузер"


def _detect_os(ua_l: str, ua: str) -> tuple[str, str]:
    if "ipad" in ua_l:
        return "ios", "iPad"
    if "iphone" in ua_l:
        return "ios", "iPhone"
    if "android" in ua_l:
        return "android", _extract_android_model(ua) or "Android"
    if "windows" in ua_l:
        return "windows", "Windows PC"
    if "macintosh" in ua_l or "mac os" in ua_l:
        return "macos", "Mac"
    if "linux" in ua_l:
        return "linux", "Linux PC"
    return "web", "Браузер"


_CLOUDFLARE_NETS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "173.245.48.0/20",
        "103.21.244.0/22",
        "103.22.200.0/22",
        "103.31.4.0/22",
        "141.101.64.0/18",
        "108.162.192.0/18",
        "190.93.240.0/20",
        "188.114.96.0/20",
        "197.234.240.0/22",
        "198.41.128.0/17",
        "162.158.0.0/15",
        "104.16.0.0/13",
        "104.24.0.0/14",
        "172.64.0.0/13",
        "131.0.72.0/22",
        "2400:cb00::/32",
        "2606:4700::/32",
        "2803:f800::/32",
        "2405:b500::/32",
        "2405:8100::/32",
        "2a06:98c0::/29",
        "2c0f:f248::/32",
    )
)


_LOCAL_NETS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "169.254.0.0/16",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)


def _location_from_request(request: Request) -> str | None:
    # Rely solely on `request.client.host` (already normalized by uvicorn's trusted `--forwarded-allow-ips`)
    # so untrusted external callers cannot spoof `X-Forwarded-For` or `CF-IPCountry`.
    raw_ip = (request.client.host if request.client else "").strip()
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    if raw_ip:
        try:
            addr = ipaddress.ip_address(raw_ip)
        except ValueError:
            addr = None

    is_local_peer = addr is not None and (addr.is_unspecified or any(addr in net for net in _LOCAL_NETS))
    is_cf_edge = addr is not None and any(addr in net for net in _CLOUDFLARE_NETS)
    is_cf_tunnel = is_local_peer and bool(request.headers.get("cf-ray"))

    if is_cf_edge or is_cf_tunnel:
        raw_country = (request.headers.get("cf-ipcountry") or "").strip().upper()
        if raw_country and raw_country not in {"XX", "T1"} and _ISO_COUNTRY_RE.match(raw_country):
            return _COUNTRY_NAMES_RU.get(raw_country, raw_country)[:64]
        return None

    if is_local_peer:
        return "Локальная сеть"
    return None


def describe_client_request(request: Request | None) -> SessionClientMeta:
    """Parse privacy-safe platform, device, client, and country/network labels from an HTTP request."""
    if request is None:
        return SessionClientMeta()
    ua = (request.headers.get("user-agent") or "").strip()
    ua_l = ua.lower()
    location = _location_from_request(request)

    if m := _NATIVE_IOS_RE.search(ua):
        device = "iPad" if "ipad" in ua_l else "iPhone"
        return SessionClientMeta(
            platform="ios",
            device_name=device,
            client_label=f"HomeMusic iOS {m.group(1)}"[:120],
            location_label=location,
        )
    if m := _NATIVE_ANDROID_RE.search(ua):
        return SessionClientMeta(
            platform="android",
            device_name=_extract_android_model(ua) or "Android",
            client_label=f"HomeMusic Android {m.group(1)}"[:120],
            location_label=location,
        )
    if (m := _NATIVE_DESKTOP_RE.search(ua)) or "tauri" in ua_l:
        platform, device = _detect_os(ua_l, ua)
        if platform == "web":
            platform, device = "windows", "Компьютер"
        ver = m.group(1) if m and m.group(1) else ""
        label = f"HomeMusic Desktop {ver}".strip()
        return SessionClientMeta(
            platform=platform,
            device_name=device,
            client_label=label[:120],
            location_label=location,
        )

    platform, device = _detect_os(ua_l, ua)
    browser = _detect_browser_label(ua)
    return SessionClientMeta(
        platform=platform[:24],
        device_name=device[:120],
        client_label=browser[:120],
        location_label=location,
    )


async def create_session(s: AsyncSession, user_id: int, request: Request | None = None) -> str:
    """Issue a fresh 365-day persistent cookie session for `user_id` and prune expired rows."""
    now = utcnow()
    token, token_hash = new_token()
    meta = describe_client_request(request)
    s.add(
        Session(
            id=token_hash,
            user_id=user_id,
            expires_at=now + timedelta(days=get_settings().session_days),
            last_seen_at=now,
            platform=meta.platform,
            device_name=meta.device_name,
            client_label=meta.client_label,
            location_label=meta.location_label,
        )
    )
    await s.execute(delete(Session).where(Session.expires_at < now))
    return token


async def login(s: AsyncSession, username: str, password: str, request: Request | None = None) -> tuple[User, str]:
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

    invalidate_auth_cache(user_id=user.id, broadcast=True)
    token = await create_session(s, user.id, request=request)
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


def _extract_bearer_pat(request: Request) -> str | None:
    raw = request.headers.get("authorization")
    if not raw:
        return None
    scheme, _, value = raw.partition(" ")
    token = value.strip()
    if scheme.lower() == "bearer" and token.startswith(api_tokens.PAT_PREFIX):
        return token
    return None


def _has_bearer_header(request: Request) -> bool:
    raw = request.headers.get("authorization") or ""
    return raw.partition(" ")[0].lower() == "bearer"


def _path_allowed_for_pat(path: str) -> bool:
    if any(path == p or path.startswith(f"{p}/") for p in _PAT_BLOCKED_PREFIXES):
        return False
    return any(path == prefix or path.startswith(f"{prefix}/") for prefix in _PAT_ALLOWED_PREFIXES)


async def _authenticate_pat(request: Request, s: AsyncSession, token: str) -> tuple[User, tuple[str, ...]]:
    hit = await api_tokens.authenticate_bearer(s, token)
    if hit is None:
        raise HTTPException(401, "Неверный или отозванный ключ доступа")
    user, scopes, token_id = hit
    if (expected := request.headers.get(ACCOUNT_HEADER)) and expected != str(user.id):
        raise HTTPException(401, "Аккаунт изменился")
    request.state.is_pat = True
    request.state.pat_scopes = scopes
    request.state.pat_id = token_id
    return user, scopes


async def _cookie_user(request: Request, s: AsyncSession) -> User:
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
            idle_ok = entry.session_last_seen_at >= session_idle_cutoff(now, entry.user.session_idle_days)
            seen_fresh = (
                entry.user.last_seen_at is not None
                and now - entry.user.last_seen_at <= SEEN_EVERY
                and now - entry.session_last_seen_at <= SEEN_EVERY
            )
            renew_not_due = entry.session_expires_at - now >= target_ttl - RENEW_EVERY
            if fresh and unexpired and idle_ok and seen_fresh and renew_not_due:
                if expected is not None and expected != str(entry.user_id):
                    raise HTTPException(401, "Аккаунт изменился")
                _session_cache.move_to_end(token_hash)
                request.state.is_pat = False
                return user_from_snapshot(entry.user)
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
    idle_cutoff = session_idle_cutoff(now, user.session_idle_days)
    if sess.last_seen_at < idle_cutoff and sess.created_at < idle_cutoff:
        await s.execute(delete(Session).where(Session.id == token_hash))
        await s.commit()
        invalidate_auth_cache(token_hash=token_hash)
        raise HTTPException(401, "Сессия завершена из-за длительного отсутствия активности")
    if user.last_seen_at is None or now - user.last_seen_at > SEEN_EVERY:
        user.last_seen_at = now
    if (not is_safe_read and sess.device_name is None) or now - sess.last_seen_at > SEEN_EVERY:
        meta = describe_client_request(request)
        sess.last_seen_at = now
        sess.platform = meta.platform
        sess.device_name = meta.device_name
        sess.client_label = meta.client_label
        sess.location_label = meta.location_label
    if sess.expires_at - now < target_ttl - RENEW_EVERY and request.headers.get("x-homemusic-accel") != "1":
        sess.expires_at = now + target_ttl
        request.state.renew_session_token = token
        request.state.renew_session_secure = is_https(request)
    # Provider resolution may take minutes and itself needs DB connections. Release the
    # authentication transaction before entering the endpoint, retaining the loaded user
    # in the shared session (expire_on_commit=False) for subsequent account updates.
    await s.commit()
    if is_safe_read:
        _store_cached_session(
            token_hash,
            sess.expires_at,
            user,
            now_mono,
            sess_last_seen_at=sess.last_seen_at,
            has_device_meta=sess.device_name is not None,
        )
    else:
        # Mutating endpoints may edit the attached User row directly; clear stale GET snapshots locally.
        invalidate_auth_cache(user_id=user.id, broadcast=False)
    request.state.is_pat = False
    return user


async def current_user(request: Request, s: AsyncSession = Depends(get_session, scope="function")) -> User:
    if bearer := _extract_bearer_pat(request):
        user, scopes = await _authenticate_pat(request, s, bearer)
        if request.method not in ("GET", "HEAD"):
            raise HTTPException(403, "Ключ доступа разрешает только чтение")
        if not _path_allowed_for_pat(request.url.path):
            raise HTTPException(403, "Ключ доступа не подходит для этого раздела")
        if "ext:audio" not in scopes:
            raise HTTPException(403, "Ключ доступа не имеет нужных прав")
        return user
    if _has_bearer_header(request):
        raise HTTPException(401, "Неверный ключ доступа")
    return await _cookie_user(request, s)


async def session_user(request: Request, s: AsyncSession = Depends(get_session, scope="function")) -> User:
    """Require an interactive cookie session — rejects Bearer PATs even when a cookie is also attached."""
    if _extract_bearer_pat(request) or _has_bearer_header(request):
        raise HTTPException(403, "Это действие доступно только в браузерной сессии")
    return await _cookie_user(request, s)


async def ext_audio_user(request: Request, s: AsyncSession = Depends(get_session, scope="function")) -> User:
    """Allow a scoped `ext:audio` Bearer PAT or an interactive cookie session."""
    if bearer := _extract_bearer_pat(request):
        user, scopes = await _authenticate_pat(request, s, bearer)
        if "ext:audio" not in scopes:
            raise HTTPException(403, "Ключ доступа не имеет права ext:audio")
        return user
    if _has_bearer_header(request):
        raise HTTPException(401, "Неверный ключ доступа")
    return await _cookie_user(request, s)


async def ext_social_user(request: Request, s: AsyncSession = Depends(get_session, scope="function")) -> User:
    """Allow a scoped `ext:social` Bearer PAT or an interactive cookie session, with fresh RBAC state."""
    if bearer := _extract_bearer_pat(request):
        user, scopes = await _authenticate_pat(request, s, bearer)
        if "ext:social" not in scopes:
            raise HTTPException(403, "Ключ доступа не имеет права ext:social")
        return await _fresh_rbac_user(user, s)
    if _has_bearer_header(request):
        raise HTTPException(401, "Неверный ключ доступа")
    return await _fresh_rbac_user(await _cookie_user(request, s), s)


async def ext_bot_user(request: Request, s: AsyncSession = Depends(get_session, scope="function")) -> User:
    """Allow a Bearer PAT with `ext:social` or `ext:audio` scope, or an interactive cookie session, with fresh RBAC."""
    if bearer := _extract_bearer_pat(request):
        user, scopes = await _authenticate_pat(request, s, bearer)
        if "ext:social" not in scopes and "ext:audio" not in scopes:
            raise HTTPException(403, "Ключ доступа не имеет прав ext:audio или ext:social")
        return await _fresh_rbac_user(user, s)
    if _has_bearer_header(request):
        raise HTTPException(401, "Неверный ключ доступа")
    return await _fresh_rbac_user(await _cookie_user(request, s), s)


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
    "SessionClientMeta",
    "admin_user",
    "build_session_cookie_header",
    "clear_auth_cache",
    "create_session",
    "current_user",
    "describe_client_request",
    "ensure_perm",
    "ext_audio_user",
    "ext_bot_user",
    "ext_social_user",
    "has_perm",
    "invalidate_auth_cache",
    "is_https",
    "login",
    "logout",
    "require_perm",
    "require_staff",
    "session_idle_cutoff",
    "session_user",
    "set_session_cookie",
    "user_navidrome",
]


def user_navidrome(user: User) -> NavidromeClient:
    """Navidrome client acting as this user (their playlists and stars)."""
    return NavidromeClient(user.nd_username, decrypt(user.nd_password_enc))
