"""The Hub's requests to outside services: which proxy each goes through, and the journal of them.

**Proxies** (`proxies`): of an account (`integration_connections.proxy_id` — the requests made with it), else of the
whole service (`service_proxies`), else none: direct. A request is of a service by its host (`SERVICES`); of an
account while the code runs with it (`account`: set by `app.integrations.credential` when an account's secret is
read, so the requests that follow are its). What is set is read from the database into memory (`refresh`): at
start, every `REFRESH_S`, and at once on a change (the other process is told: `app.relay`, «proxies»).

**The journal** (`outbound_requests`): one row a request — the service, method, host, path with the names of its
query (never the values: tokens and keys travel there), what it was made for (`purpose`: the job, the page, the
loop), the account or key, the proxy, the answer's status or the error, how long it took. Written in batches every
`FLUSH_S` (a row a request would load the database the journal is to watch), kept `KEEP_DAYS`.

The ways out, each of them here:
- httpx (most services: `app.net.make_client`) — `RoutingTransport` picks the proxy of every request and writes it;
- `requests` (yt-dlp) — `install_requests_hook`; `wreq` (spotapi, the Spotify catalog) — `install_spotapi_hook`;
- yt-dlp, the Spotify session (another process), Telegram — the proxy from `proxy_url`, one row a call (`record`).
Requests to the Hub's own services (Navidrome, the embedder, the PO-token server) are none of this.
"""

from __future__ import annotations

import asyncio
import contextvars
import ipaddress
import logging
import re
import time
from collections import deque
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import parse_qsl, quote, urlsplit

import httpx
import requests
from spotapi import SpotAPIError
from spotapi.connection.http import HTTPClient
from sqlalchemy import delete, insert, select
from sqlalchemy.exc import SQLAlchemyError

from app import relay
from app.config import get_settings
from app.db import session_scope
from app.models.base import utcnow
from app.models.integrations import IntegrationConnection
from app.models.outbound import OutboundRequest, Proxy, ServiceProxy
from app.proxy_manager import (
    NoAvailableProxyError,
    ProxyManagerClient,
    ProxyManagerError,
    ProxySlot,
    redact_proxy_url,
)
from app.relay import role
from app.security import decrypt

log = logging.getLogger(__name__)

FLUSH_S = 15.0
KEEP_DAYS = 7
REFRESH_S = 120.0
MAX_BUFFER = 20_000
SWEEP_BATCH = 10_000

# a service: the hosts it is reached at (exact, or «*.» — the host and every name under it). The first that fits.
SERVICES: dict[str, tuple[str, ...]] = {
    "yandex": ("*.music.yandex.net", "music.yandex.ru", "*.music.yandex.ru", "oauth.yandex.ru", "ya.ru",
               "*.storage.yandex.net", "*.yandex.net", "*.yandex.ru"),
    "spotify": ("*.spotify.com", "*.spotifycdn.com", "*.scdn.co"),
    "apple": ("*.apple.com", "*.mzstatic.com"),
    "deezer": ("*.deezer.com", "*.dzcdn.net"),
    "lastfm": ("ws.audioscrobbler.com", "*.last.fm", "*.lastfm.freetls.fastly.net"),
    "musicbrainz": ("*.musicbrainz.org", "musicbrainz.org", "coverartarchive.org", "*.coverartarchive.org", "*.archive.org"),
    "listenbrainz": ("*.listenbrainz.org",),
    "vk": ("*.vk.com", "vk.com", "*.vk.ru", "*.userapi.com", "*.vkuser.net"),
    # yt3.googleusercontent.com: YouTube's channel pictures
    "youtube": ("*.youtube.com", "youtube.com", "youtu.be", "*.googlevideo.com", "*.ytimg.com", "*.ggpht.com",
                "*.googleusercontent.com"),
    "soundcloud": ("*.soundcloud.com", "soundcloud.com", "*.sndcdn.com", "*.soundcloud.cloud"),
    "hitmos_fm": ("*.hitmos.fm",),
    "hitmoz": ("*.hitmoz.org", "*.hitmoz.com", "hitmoz.com", "*.hitmotop.com", "hitmos.me", "*.hitmos.me"),
    "ai": ("openrouter.ai", "*.openrouter.ai", "api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com"),
    "google": ("*.googleapis.com", "accounts.google.com", "*.google.com"),
    "telegram": ("api.telegram.org",),
    "lyrics": ("lrclib.net", "*.lrclib.net", "lrc.red", "*.lrc.red", "music.163.com", "*.music.163.com",
               "lyricsplus.prjktla.workers.dev", "lyricsplus.binimum.org", "www.amalgama-lab.com", "amalgama-lab.com"),
    "genius": ("genius.com", "*.genius.com", "api.genius.com"),
    "ipinfo": ("ipinfo.io",),
}
# what the admin page offers to give a proxy of its own
SERVICE_NAMES = {
    "yandex": "Яндекс Музыка", "spotify": "Spotify", "apple": "Apple Music", "deezer": "Deezer", "lastfm": "Last.fm",
    "musicbrainz": "MusicBrainz", "listenbrainz": "ListenBrainz", "vk": "ВКонтакте", "youtube": "YouTube",
    "soundcloud": "SoundCloud", "hitmos_fm": "hitmos.fm", "hitmoz": "hitmoz", "ai": "ИИ", "google": "Google",
    "telegram": "Telegram", "lyrics": "Тексты песен", "genius": "Genius", "ipinfo": "ipinfo.io",
}
_SECRET_NAMES = ("token", "key", "secret", "password", "sign", "signature", "auth", "session", "sig", "code")

# Concrete primary domains per service — reported to `proxy-manager` as project `declared_domains` and slot `target_domains`.
_SERVICE_DOMAINS: dict[str, tuple[str, ...]] = {
    "yandex": ("api.music.yandex.net", "music.yandex.ru"),
    "spotify": ("api.spotify.com", "api-partner.spotify.com", "open.spotify.com",
                "spclient.wg.spotify.com", "apresolve.spotify.com", "accounts.spotify.com"),
    "apple": ("amp-api.music.apple.com", "api.music.apple.com", "itunes.apple.com"),
    "deezer": ("api.deezer.com",),
    "lastfm": ("ws.audioscrobbler.com",),
    "musicbrainz": ("musicbrainz.org", "coverartarchive.org"),
    "listenbrainz": ("api.listenbrainz.org",),
    "vk": ("api.vk.com", "vk.com"),
    "youtube": ("www.youtube.com", "music.youtube.com"),
    "soundcloud": ("soundcloud.com", "api-v2.soundcloud.com", "api.soundcloud.com"),
    "hitmos_fm": ("rus.hitmos.fm",),
    "hitmoz": ("ru.hitmoz.org", "rus.hitmotop.com", "hitmos.me", "eu.hitmoz.com"),
    "ai": ("openrouter.ai", "api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com"),
    "google": ("www.googleapis.com", "oauth2.googleapis.com", "accounts.google.com"),
    "telegram": ("api.telegram.org",),
    "lyrics": ("lrclib.net", "lrc.red", "music.163.com", "www.amalgama-lab.com"),
    "genius": ("genius.com", "api.genius.com"),
    "ipinfo": ("ipinfo.io",),
}
EXCLUSIVE_DOMAINS: tuple[str, ...] = ("spclient.wg.spotify.com", "accounts.spotify.com")
_IDEMPOTENT_METHODS = frozenset({"GET", "HEAD"})
# Cloudflare blocks httpx's HTTP/2 fingerprint on genius.com with 403 while HTTP/1.1 succeeds.
_HTTP1_SERVICES: frozenset[str] = frozenset({"musicbrainz", "genius"})


def _ai_host() -> str:
    return (urlsplit(get_settings().llm_base_url).hostname or "").lower()


def _pm_hosts() -> set[str]:
    s = get_settings()
    hosts: set[str] = set()
    if s.proxy_manager_api_url:
        h = (urlsplit(s.proxy_manager_api_url).hostname or "").lower().rstrip(".")
        if h:
            hosts.add(h)
    if s.proxy_manager_proxy_addr:
        raw = s.proxy_manager_proxy_addr.strip()
        h = (urlsplit(raw if "://" in raw else f"http://{raw}").hostname or "").lower().rstrip(".")
        if h:
            hosts.add(h)
    return hosts


def _service_domains(service: str) -> list[str]:
    domains = list(_SERVICE_DOMAINS.get(service, ()))
    if service == "ai":
        ai_h = _ai_host()
        if ai_h and "." in ai_h and ai_h not in domains:
            with suppress(ValueError):
                if ipaddress.ip_address(ai_h).is_global:
                    domains.append(ai_h)
            if ai_h not in domains and ai_h != "host.docker.internal":
                try:
                    ipaddress.ip_address(ai_h)
                except ValueError:
                    domains.append(ai_h)
    return domains


def _declared_domains() -> list[str]:
    seen: list[str] = []
    for svc in SERVICE_NAMES:
        for d in _service_domains(svc):
            if d not in seen:
                seen.append(d)
    return seen


def service_of(host: str | None) -> str | None:
    """The service of a host; None: the Hub's own (a name without a dot, a private address) — not journaled."""
    h = (host or "").lower().rstrip(".")
    if not h or "." not in h or h in ("host.docker.internal",) or h in _pm_hosts():
        return None
    with suppress(ValueError):
        if not ipaddress.ip_address(h).is_global:
            return None
    if h == _ai_host():  # the AI is wherever LLM_BASE_URL says (Cloudflare's gateway, a provider of one's own)
        return "ai"
    for service, patterns in SERVICES.items():
        for p in patterns:
            if (p.startswith("*.") and (h == p[2:] or h.endswith(p[1:]))) or h == p:
                return service
    parts = h.split(".")
    return ".".join(parts[-2:])[:32]  # another: its domain


def clean_path(url: str) -> str:
    """The path and the names of the query, without their values."""
    u = urlsplit(url)
    names = list(dict.fromkeys(k for k, _ in parse_qsl(u.query, keep_blank_values=True)))
    path = quote(u.path or "/", safe="/:@-._~!$&'()*+,;=%")
    return (path + ("?" + "&".join(names) if names else ""))[:500]


# --- what the code runs for, and with ---------------------------------------------------------------------------

_purpose: contextvars.ContextVar[str | None] = contextvars.ContextVar("hm_purpose", default=None)
_account: contextvars.ContextVar[int | None] = contextvars.ContextVar("hm_account", default=None)


@contextmanager
def purpose(what: str):
    token = _purpose.set(what[:100])
    try:
        yield
    finally:
        _purpose.reset(token)


def set_purpose(what: str | None) -> None:
    _purpose.set(what[:100] if what else None)


def use_account(connection_id: int | None) -> None:
    """The requests that follow, in this task, are made with this account (`integrations.credential`)."""
    _account.set(connection_id)


@contextmanager
def account(connection_id: int | None):
    token = _account.set(connection_id)
    try:
        yield
    finally:
        _account.reset(token)


_ID_SEGMENT = re.compile(r"^(?=.*[0-9:]).+$")


class PurposeMiddleware:
    """A request to the Hub's API: its outside requests were made for it — «GET /api/catalog/artist/{}»."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/api/"):
            path = "/".join("{}" if _ID_SEGMENT.match(p) else p for p in scope["path"].split("/"))
            token = _purpose.set(f"{scope['method']} {path}"[:100])
            try:
                return await self.app(scope, receive, send)
            finally:
                _purpose.reset(token)
        return await self.app(scope, receive, send)


# --- the proxies, as set ----------------------------------------------------------------------------------------

@dataclass
class _Set:
    urls: dict[int, str] = field(default_factory=dict)  # proxy -> its address with the login
    services: dict[str, int] = field(default_factory=dict)
    accounts: dict[int, int] = field(default_factory=dict)
    pm_services: dict[str, ProxySlot] = field(default_factory=dict)
    pm_accounts: dict[int, ProxySlot] = field(default_factory=dict)
    pm_url_to_slot: dict[str, str] = field(default_factory=dict)


_set = _Set()
_refreshed_at = 0.0
_pm_client: ProxyManagerClient | None = None
_pm_ready = False
_pm_config_key: tuple[str, str, str, str] | None = None


def proxy_manager_enabled() -> bool:
    s = get_settings()
    return bool(s.proxy_manager_enabled and s.proxy_manager_api_url.strip())


def proxy_route(service: str | None, connection_id: int | None = None) -> tuple[int | None, str | None, str | None]:
    """`(db_proxy_id, proxy_url, pm_slot_id)` for a request to `service`, made with `connection_id` (or current account)."""
    cid = connection_id if connection_id is not None else _account.get()
    if cid is not None:
        if (slot := _set.pm_accounts.get(cid)) is not None:
            return (None, slot.http_url, slot.slot_id)
        if (pid := _set.accounts.get(cid)) is not None and (url := _set.urls.get(pid)):
            return (pid, url, None)
    if service is not None:
        if (slot := _set.pm_services.get(service)) is not None:
            return (None, slot.http_url, slot.slot_id)
        if (pid := _set.services.get(service)) is not None and (url := _set.urls.get(pid)):
            return (pid, url, None)
    return (None, None, None)


def proxy_url(service: str | None, connection_id: int | None = None) -> tuple[int | None, str | None]:
    """(the proxy's id, its address) for a request to `service`, made with the account `connection_id` (by default
    the current one); (None, None): direct."""
    pid, url, _ = proxy_route(service, connection_id)
    return (pid, url)


def address(protocol: str, host: str, port: int, login: str | None, password: str | None) -> str:
    auth = f"{quote(login, safe='')}:{quote(password or '', safe='')}@" if login else ""
    return f"{protocol}://{auth}{host}:{port}"


def _parse_csv(raw: str) -> list[str]:
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


async def _ensure_pm_client() -> ProxyManagerClient | None:
    global _pm_client, _pm_ready, _pm_config_key
    s = get_settings()
    if not (s.proxy_manager_enabled and s.proxy_manager_api_url.strip()):
        if _pm_client is not None:
            old, _pm_client, _pm_ready, _pm_config_key = _pm_client, None, False, None
            with suppress(httpx.HTTPError, OSError, RuntimeError):
                await old.aclose()
        return None

    key = (
        s.proxy_manager_api_url.strip().rstrip("/"),
        s.proxy_manager_proxy_addr.strip(),
        (s.proxy_manager_project or "homemusic").strip(),
        s.proxy_manager_api_key.strip(),
    )
    if _pm_client is None or _pm_config_key != key:
        if _pm_client is not None:
            with suppress(httpx.HTTPError, OSError, RuntimeError):
                await _pm_client.aclose()
        _pm_client = ProxyManagerClient(
            api_url=key[0],
            proxy_addr=key[1],
            project_slug=key[2],
            api_key=key[3],
        )
        _pm_client.start_telemetry()
        _pm_ready = False
        _pm_config_key = key
    return _pm_client


async def _refresh_proxy_manager(
    db_services: dict[str, int],
    db_accounts: list[tuple[int, str, str | None]],
) -> tuple[dict[str, ProxySlot], dict[int, ProxySlot]]:
    global _pm_ready
    client = await _ensure_pm_client()
    if client is None:
        return {}, {}

    s = get_settings()
    pm_services = dict(_set.pm_services)
    pm_accounts = dict(_set.pm_accounts)
    try:
        if not _pm_ready:
            await client.healthz()
            await client.ensure_project(
                name="HomeMusic",
                declared_domains=_declared_domains(),
                exclusive_domains=list(EXCLUSIVE_DOMAINS),
                default_max_accounts_per_proxy=1,
                allow_direct_credentials=False,
            )
            _pm_ready = True
    except (httpx.HTTPError, ProxyManagerError, OSError, TimeoutError) as e:
        log.warning("proxy-manager unavailable (%s): %s", client.api_url, redact_proxy_url(f"{type(e).__name__}: {e}"))
        return pm_services, pm_accounts

    tags = _parse_csv(s.proxy_manager_tags)
    configured_svcs = [svc.lower() for svc in _parse_csv(s.proxy_manager_services) if svc.lower() in SERVICE_NAMES]
    target_svcs = configured_svcs if configured_svcs else list(db_services.keys())

    next_services: dict[str, ProxySlot] = {}
    for svc in target_svcs:
        try:
            slot = await client.ensure_slot(
                f"svc:{svc}",
                label=f"{SERVICE_NAMES.get(svc, svc)} ({svc})",
                required_tags=tags,
                target_domains=_service_domains(svc),
                isolation_mode="shared_by_domain",
                failover_mode="per_domain",
            )
            next_services[svc] = slot
        except NoAvailableProxyError as e:
            log.warning("%s", redact_proxy_url(str(e)))
            if svc in pm_services:
                next_services[svc] = pm_services[svc]
        except (httpx.HTTPError, ProxyManagerError, OSError, TimeoutError) as e:
            log.warning("proxy-manager: ensure_slot(svc:%s) failed: %s", svc, redact_proxy_url(f"{type(e).__name__}: {e}"))
            if svc in pm_services:
                next_services[svc] = pm_services[svc]

    next_accounts: dict[int, ProxySlot] = {}
    for conn_id, provider, acct in db_accounts:
        try:
            slot = await client.ensure_slot(
                f"acc:{conn_id}",
                label=f"{provider}:{acct or conn_id}",
                required_tags=tags,
                target_domains=_service_domains(provider),
                isolation_mode="shared_by_domain",
                failover_mode="per_domain",
            )
            next_accounts[conn_id] = slot
        except NoAvailableProxyError as e:
            log.warning("%s", redact_proxy_url(str(e)))
            if conn_id in pm_accounts:
                next_accounts[conn_id] = pm_accounts[conn_id]
        except (httpx.HTTPError, ProxyManagerError, OSError, TimeoutError) as e:
            log.warning("proxy-manager: ensure_slot(acc:%s) failed: %s", conn_id, redact_proxy_url(f"{type(e).__name__}: {e}"))
            if conn_id in pm_accounts:
                next_accounts[conn_id] = pm_accounts[conn_id]

    return next_services, next_accounts


async def delete_account_slot(connection_id: int) -> None:
    """Remove the sticky proxy-manager slot when a proxied integration account is disconnected."""
    slot = _set.pm_accounts.get(connection_id)
    if slot is None or _pm_client is None:
        return
    try:
        await _pm_client.delete_slot(slot.slot_id)
        log.info("proxy-manager: deleted slot %s for acc:%s", slot.slot_id, connection_id)
    except (httpx.HTTPError, ProxyManagerError, OSError, TimeoutError) as e:
        log.warning("proxy-manager: delete_slot(%s) failed: %s", slot.slot_id, redact_proxy_url(f"{type(e).__name__}: {e}"))
    changed()


async def swap_slot(slot_id: str, *, target_proxy_id: str | None = None, reason: str = "admin_swap") -> dict[str, object]:
    """Trigger a proxy-manager hot-swap for `slot_id` and refresh cached slot metadata."""
    if _pm_client is None:
        raise ProxyManagerError("proxy-manager is not enabled")
    res = await _pm_client.swap_slot(slot_id, target_proxy_id=target_proxy_id, reason=reason, cancel_active_tunnels=True)
    await refresh()
    return res


def proxy_manager_status() -> dict[str, object] | None:
    """Non-secret snapshot of proxy-manager state and active slots for the admin UI."""
    if not proxy_manager_enabled():
        return None
    s = get_settings()
    slots: list[dict[str, object]] = []
    for svc, slot in sorted(_set.pm_services.items()):
        slots.append({
            "kind": "service",
            "key": svc,
            "slot_id": slot.slot_id,
            "external_identity_id": slot.external_identity_id,
            "primary_proxy_id": slot.primary_proxy_id,
            "primary_exit_ip": slot.primary_exit_ip,
        })
    for cid, slot in sorted(_set.pm_accounts.items()):
        slots.append({
            "kind": "account",
            "key": str(cid),
            "slot_id": slot.slot_id,
            "external_identity_id": slot.external_identity_id,
            "primary_proxy_id": slot.primary_proxy_id,
            "primary_exit_ip": slot.primary_exit_ip,
        })
    return {
        "enabled": True,
        "ready": _pm_ready,
        "project": (s.proxy_manager_project or "homemusic").strip(),
        "api_url": s.proxy_manager_api_url.strip().rstrip("/"),
        "proxy_addr": s.proxy_manager_proxy_addr.strip(),
        "slots": slots,
    }


async def refresh() -> None:
    """What is set, read anew."""
    global _set, _refreshed_at

    async with session_scope() as s:
        proxies = list(await s.scalars(select(Proxy)))
        services = (await s.execute(select(ServiceProxy.service, ServiceProxy.proxy_id))).all()
        accounts_full = (await s.execute(
            select(IntegrationConnection.id, IntegrationConnection.proxy_id,
                   IntegrationConnection.provider, IntegrationConnection.account)
            .where(IntegrationConnection.proxy_id.is_not(None))
        )).all()
    urls = {}
    for p in proxies:
        try:
            password = decrypt(p.password_enc) if p.password_enc else None
        except (RuntimeError, ValueError):
            log.warning("proxy %s: its password is not read", p.id)
            continue
        urls[p.id] = address(p.protocol, p.host, p.port, p.login, password)
    svc_map = dict(services)
    acct_map = {row[0]: row[1] for row in accounts_full}
    pm_services, pm_accounts = await _refresh_proxy_manager(
        svc_map, [(row[0], row[2], row[3]) for row in accounts_full]
    )
    pm_url_to_slot: dict[str, str] = {}
    for slot in (*pm_services.values(), *pm_accounts.values()):
        pm_url_to_slot[slot.http_url] = slot.slot_id
        pm_url_to_slot[slot.socks5_url] = slot.slot_id

    _set = _Set(
        urls=urls,
        services=svc_map,
        accounts=acct_map,
        pm_services=pm_services,
        pm_accounts=pm_accounts,
        pm_url_to_slot=pm_url_to_slot,
    )
    _refreshed_at = time.monotonic()


def changed() -> None:
    """Something was set: read anew here, and in the other process."""

    relay.send("proxies")
    _later(refresh())


def _later(work) -> None:
    task = asyncio.get_running_loop().create_task(work)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


# --- the journal ------------------------------------------------------------------------------------------------

_buffer: deque[dict[str, object]] = deque(maxlen=MAX_BUFFER)
_tasks: set[asyncio.Task] = set()
_running: list[asyncio.Task] = []


def record(*, service: str, method: str, host: str, path: str, elapsed_s: float, status: int | None = None,
           error: str | None = None, size: int | None = None, proxy_id: int | None = None,
           auth: str | None = None, connection_id: int | None = None) -> None:
    """One request into the journal (written with the next batch). Thread-safe: `requests` calls it from threads."""

    cid = connection_id if connection_id is not None else _account.get()
    now = utcnow()
    safe_error = redact_proxy_url(error)[:300] if error else None
    _buffer.append({
        "started_at": now - timedelta(seconds=elapsed_s),
        "service": service[:32], "method": method[:10], "host": host[:255], "path": path[:500],
        "purpose": _purpose.get(), "auth": "account" if cid is not None else auth, "connection_id": cid,
        "proxy_id": proxy_id, "status": status, "error": safe_error,
        "elapsed_ms": max(0, int(elapsed_s * 1000)), "bytes": size, "process": role(),
    })


def _keyed(headers: httpx.Headers | set[str], url: str) -> str | None:
    """The request carries a key or a token of its own (an API key, not an account of the Hub's)."""
    if any(h in headers for h in ("authorization", "x-api-key", "api-key")):
        return "key"
    query = urlsplit(url).query.lower()
    return "key" if any(f"{n}=" in query for n in ("api_key", "apikey", "key", "token", "access_token")) else None


class RoutingTransport(httpx.AsyncBaseTransport):
    """httpx's transport that sends each request through the proxy set for it, or direct, and journals it."""

    def __init__(self, *, http2: bool = True):
        self.http2 = http2
        self._by_proxy: dict[tuple[str | None, bool], httpx.AsyncHTTPTransport] = {}

    def _transport(self, url: str | None, *, http2: bool | None = None) -> httpx.AsyncHTTPTransport:
        use_h2 = self.http2 if http2 is None else http2
        key = (url, use_h2)
        t = self._by_proxy.get(key)
        if t is None:
            limits = httpx.Limits(max_connections=100, max_keepalive_connections=30, keepalive_expiry=60.0)
            t = self._by_proxy[key] = httpx.AsyncHTTPTransport(proxy=url, http2=use_h2, limits=limits)
        return t

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        service = service_of(request.url.host)
        if service is None:
            return await self._transport(None).handle_async_request(request)
        pid, url, slot_id = proxy_route(service)
        use_h2 = self.http2 and service not in _HTTP1_SERVICES
        t0 = time.monotonic()
        req_path = clean_path(str(request.url))
        req_auth = _keyed(request.headers, str(request.url))
        # Hot-Swap keep-alive recovery: allow at most 1 automatic retry strictly for idempotent GET/HEAD requests
        # when proxy-manager cuts an active tunnel during a swap; mutating methods are never retried blindly.
        can_retry = slot_id is not None and request.method.upper() in _IDEMPOTENT_METHODS
        try:
            try:
                t = self._transport(url) if use_h2 == self.http2 else self._transport(url, http2=use_h2)
                response = await t.handle_async_request(request)
            except (httpx.ProxyError, httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError,
                    httpx.ConnectError, ConnectionResetError):
                if not can_retry:
                    raise
                t = self._transport(url) if use_h2 == self.http2 else self._transport(url, http2=use_h2)
                response = await t.handle_async_request(request)
        except (httpx.HTTPError, OSError, TimeoutError) as e:
            record(
                service=service, method=request.method, host=request.url.host, path=req_path,
                proxy_id=pid, auth=req_auth, elapsed_s=time.monotonic() - t0, error=f"{type(e).__name__}: {e}",
            )
            raise
        elapsed_s = time.monotonic() - t0
        if slot_id is not None and _pm_client is not None:
            _pm_client.enqueue_telemetry(
                slot_id=slot_id, domain=request.url.host, status_code=response.status_code, latency_ms=elapsed_s * 1000.0
            )
        size = response.headers.get("content-length")
        record(
            service=service, method=request.method, host=request.url.host, path=req_path,
            proxy_id=pid, auth=req_auth, elapsed_s=elapsed_s, status=response.status_code,
            size=int(size) if size and size.isdigit() else None,
        )
        return response

    async def aclose(self) -> None:
        for t in self._by_proxy.values():
            await t.aclose()
        self._by_proxy.clear()


_requests_hooked = False


def install_requests_hook() -> None:
    """`requests` (the Yandex Music client) journaled as httpx is. Its proxy is the client's own (`proxy_url`)."""
    global _requests_hooked
    if _requests_hooked:
        return

    send = requests.Session.send

    def journaled(session, req, **kwargs):
        u = urlsplit(req.url)
        service = service_of(u.hostname)
        if service is None:
            return send(session, req, **kwargs)
        proxies = kwargs.get("proxies") or session.proxies or {}
        used = proxies.get(u.scheme) or proxies.get("all")
        slot_id = _set.pm_url_to_slot.get(used) if used else None
        pid = next((i for i, a in _set.urls.items() if a == used), None) if (used and slot_id is None) else None
        method = (req.method or "GET").upper()
        can_retry = slot_id is not None and method in _IDEMPOTENT_METHODS
        t0 = time.monotonic()
        req_host = u.hostname or ""
        req_path = clean_path(req.url)
        req_auth = _keyed({k.lower() for k in req.headers}, req.url)
        try:
            try:
                response = send(session, req, **kwargs)
            except (requests.exceptions.ProxyError, requests.exceptions.ConnectionError, ConnectionResetError):
                if not can_retry:
                    raise
                response = send(session, req, **kwargs)
        except (requests.RequestException, OSError, TimeoutError) as e:
            record(
                service=service, method=method, host=req_host, path=req_path,
                proxy_id=pid, auth=req_auth, elapsed_s=time.monotonic() - t0, error=f"{type(e).__name__}: {e}",
            )
            raise
        elapsed_s = time.monotonic() - t0
        if slot_id is not None and _pm_client is not None:
            _pm_client.enqueue_telemetry(
                slot_id=slot_id, domain=req_host, status_code=response.status_code, latency_ms=elapsed_s * 1000.0
            )
        size = response.headers.get("content-length")
        record(
            service=service, method=method, host=req_host, path=req_path,
            proxy_id=pid, auth=req_auth, elapsed_s=elapsed_s, status=response.status_code,
            size=int(size) if size and size.isdigit() else None,
        )
        return response

    requests.Session.send = journaled
    _requests_hooked = True


_spotapi_hooked = False


def install_spotapi_hook() -> None:
    """spotapi (the Spotify catalog) sends its requests by `wreq`, not by httpx: each of them — one row for its
    attempts together — is journaled here. Its proxy is the one its session was opened with (`SpotifyCatalog`)."""
    global _spotapi_hooked
    if _spotapi_hooked:
        return
    request = HTTPClient.request

    async def journaled(self, method, url, *args, **kwargs):
        u = urlsplit(url)
        service = service_of(u.hostname)
        if service is None:
            return await request(self, method, url, *args, **kwargs)
        pid, _, slot_id = proxy_route(service, None)
        t0 = time.monotonic()
        common = {"service": service, "method": str(method), "host": u.hostname or "", "path": clean_path(url),
                  "proxy_id": pid, "auth": None}
        try:
            response = await request(self, method, url, *args, **kwargs)
        except (SpotAPIError, OSError, TimeoutError) as e:
            record(**common, elapsed_s=time.monotonic() - t0, error=f"{type(e).__name__}: {e}")
            raise
        elapsed_s = time.monotonic() - t0
        try:
            status = response.status_code.as_int()
        except (AttributeError, TypeError, ValueError):
            status = None
        if slot_id is not None and status is not None and _pm_client is not None:
            _pm_client.enqueue_telemetry(
                slot_id=slot_id, domain=u.hostname or "", status_code=status, latency_ms=elapsed_s * 1000.0
            )
        record(**common, elapsed_s=elapsed_s, status=status, size=len(getattr(response, "body", b"") or b"") or None)
        return response

    HTTPClient.request = journaled
    _spotapi_hooked = True


async def flush() -> int:
    if not _buffer:
        return 0
    rows = []
    while _buffer and len(rows) < 2000:
        rows.append(_buffer.popleft())

    try:
        async with session_scope() as s:
            await s.execute(insert(OutboundRequest), rows)
    except (SQLAlchemyError, OSError) as e:
        log.warning("outbound: %s requests not journaled: %r", len(rows), e)
        return 0
    return len(rows)


async def sweep() -> int:
    cutoff = utcnow() - timedelta(days=KEEP_DAYS)
    total = 0
    for _ in range(50):
        async with session_scope() as s:
            old_ids = (
                select(OutboundRequest.id)
                .where(OutboundRequest.started_at < cutoff)
                .order_by(OutboundRequest.started_at)
                .limit(SWEEP_BATCH)
            )
            r = await s.execute(delete(OutboundRequest).where(OutboundRequest.id.in_(old_ids)))
            deleted = r.rowcount or 0
        total += deleted
        if deleted < SWEEP_BATCH:
            break
        await asyncio.sleep(0.05)
    return total


async def _loop(sweeping: bool) -> None:
    swept_at = time.monotonic()
    while True:
        await asyncio.sleep(FLUSH_S)
        while await flush() >= 2000:
            pass
        if time.monotonic() - _refreshed_at > REFRESH_S:
            try:
                await refresh()
            except (SQLAlchemyError, OSError) as e:
                log.info("outbound: proxies not read: %r", e)
        if sweeping and time.monotonic() - swept_at > 3600:
            swept_at = time.monotonic()
            try:
                if n := await sweep():
                    log.info("outbound: %s old requests let go", n)
            except (SQLAlchemyError, OSError) as e:
                log.info("outbound: sweep failed: %r", e)


async def start(*, sweeping: bool) -> None:
    install_requests_hook()
    install_spotapi_hook()
    try:
        await refresh()
    except (SQLAlchemyError, OSError) as e:
        log.warning("outbound: proxies not read: %r", e)
    _running.append(asyncio.create_task(_loop(sweeping), name="outbound"))


async def stop() -> None:
    global _pm_client, _pm_ready, _pm_config_key
    for t in _running:
        t.cancel()
    await asyncio.gather(*_running, return_exceptions=True)
    _running.clear()
    if _pm_client is not None:
        old, _pm_client, _pm_ready, _pm_config_key = _pm_client, None, False, None
        with suppress(httpx.HTTPError, OSError, RuntimeError):
            await old.aclose()
    await flush()


def _relayed(msg: dict[str, object]) -> None:
    _later(refresh())


def _register() -> None:
    relay.on("proxies")(_relayed)


_register()
