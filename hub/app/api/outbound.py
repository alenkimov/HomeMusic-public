"""The admin's page of the Hub's outside requests (`app.outbound`): the proxies, what goes through them, the journal."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import unquote, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import outbound, outbound_journal
from app.auth import admin_user
from app.db import get_session
from app.models.accounts import User
from app.models.base import utcnow
from app.models.integrations import IntegrationConnection
from app.models.outbound import Proxy, ServiceProxy
from app.proxy_manager import ProxyManagerError, redact_proxy_url
from app.schema import Schema
from app.security import decrypt, encrypt

router = APIRouter(prefix="/api/admin", tags=["admin"])

PROTOCOLS = ("http", "https", "socks5", "socks5h")
CHECK_URL = "https://ipinfo.io/json"


class ProxyOut(Schema):
    id: int
    name: str | None
    protocol: str
    host: str
    port: int
    login: str | None
    has_password: bool
    ip: str | None
    country_code: str | None
    checked_at: datetime | None
    check_ok: bool | None
    check_error: str | None


class OutboundServiceOut(Schema):
    service: str
    name: str
    proxy_id: int | None


class AccountOut(Schema):
    id: int
    provider: str
    account: str | None
    owner: str | None
    plan: str | None
    proxy_id: int | None


class ProxyManagerSlotOut(Schema):
    kind: Literal["service", "account"]
    key: str
    slot_id: str
    external_identity_id: str
    primary_proxy_id: str | None = None
    primary_exit_ip: str | None = None


class ProxyManagerStatusOut(Schema):
    enabled: bool
    ready: bool
    project: str
    api_url: str
    proxy_addr: str
    slots: list[ProxyManagerSlotOut]


class ProxiesOut(Schema):
    proxies: list[ProxyOut]
    services: list[OutboundServiceOut]
    accounts: list[AccountOut]
    proxy_manager: ProxyManagerStatusOut | None = None


class SlotSwapIn(Schema):
    target_proxy_id: str | None = None
    reason: str = Field(default="admin_swap", max_length=100)


class ProxyIn(Schema):
    """`url`: «socks5://login:password@host:port» (the protocol by default http)."""

    url: str = Field(min_length=3, max_length=600)
    name: str | None = Field(default=None, max_length=100)


class ProxyChoice(Schema):
    proxy_id: int | None


def _out(p: Proxy) -> ProxyOut:
    return ProxyOut(id=p.id, name=p.name, protocol=p.protocol, host=p.host, port=p.port, login=p.login,
                    has_password=bool(p.password_enc), ip=p.ip, country_code=p.country_code, checked_at=p.checked_at,
                    check_ok=p.check_ok, check_error=p.check_error)


def parse_url(url: str) -> tuple[str, str, int, str | None, str | None]:
    raw = url.strip()
    if "://" not in raw:
        raw = "http://" + raw
    u = urlsplit(raw)
    protocol = u.scheme.lower()
    if protocol not in PROTOCOLS:
        raise HTTPException(400, f"Протокол прокси: {', '.join(PROTOCOLS)}")
    try:
        port = u.port
    except ValueError:
        port = None
    if not u.hostname or not port:
        raise HTTPException(400, "Нужен адрес вида protocol://логин:пароль@хост:порт")
    return protocol, u.hostname, port, unquote(u.username) if u.username else None, unquote(u.password) if u.password else None


@router.get("/proxies", response_model=ProxiesOut)
async def proxies(_: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")):
    rows = await outbound_journal.proxies(s)
    bound = await outbound_journal.bound(s)
    accounts = await outbound_journal.accounts(s)
    pm = outbound.proxy_manager_status()
    return ProxiesOut(
        proxies=[_out(p) for p in rows],
        services=[OutboundServiceOut(service=k, name=n, proxy_id=bound.get(k)) for k, n in outbound.SERVICE_NAMES.items()],
        accounts=[AccountOut(id=c.id, provider=c.provider, account=c.account, owner=owner, plan=c.plan,
                             proxy_id=c.proxy_id) for c, owner in accounts],
        proxy_manager=ProxyManagerStatusOut.model_validate(pm) if pm else None,
    )


@router.post("/proxies/slots/{slot_id}/swap")
async def swap_pm_slot(slot_id: str, body: SlotSwapIn | None = None, _: User = Depends(admin_user)):
    try:
        return await outbound.swap_slot(
            slot_id,
            target_proxy_id=body.target_proxy_id if body else None,
            reason=body.reason if body else "admin_swap",
        )
    except (ProxyManagerError, httpx.HTTPError, OSError) as e:
        raise HTTPException(502, redact_proxy_url(f"proxy-manager: {e}")[:300]) from None


@router.post("/proxies", response_model=ProxyOut)
async def add_proxy(body: ProxyIn, _: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")):
    protocol, host, port, login, password = parse_url(body.url)
    p = Proxy(name=(body.name or "").strip() or None, protocol=protocol, host=host, port=port, login=login,
              password_enc=encrypt(password) if password else None)
    s.add(p)
    try:
        await s.commit()
    except IntegrityError:
        raise HTTPException(409, "Такой прокси уже есть") from None
    outbound.changed()
    return _out(p)


@router.patch("/proxies/{proxy_id}", response_model=ProxyOut)
async def change_proxy(proxy_id: int, body: ProxyIn, _: User = Depends(admin_user),
                       s: AsyncSession = Depends(get_session, scope="function")):
    p = await s.get(Proxy, proxy_id)
    if p is None:
        raise HTTPException(404, "Прокси не найден")
    protocol, host, port, login, password = parse_url(body.url)
    p.name = (body.name or "").strip() or None
    p.protocol, p.host, p.port, p.login = protocol, host, port, login
    if password is not None or login is None:
        p.password_enc = encrypt(password) if password else None
    p.ip = p.country_code = p.checked_at = p.check_ok = p.check_error = None
    try:
        await s.commit()
    except IntegrityError:
        raise HTTPException(409, "Такой прокси уже есть") from None
    outbound.changed()
    return _out(p)


@router.delete("/proxies/{proxy_id}", status_code=204)
async def drop_proxy(proxy_id: int, _: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")):
    await outbound_journal.drop_proxy(s, proxy_id)
    await s.commit()
    outbound.changed()


@router.post("/proxies/{proxy_id}/check", response_model=ProxyOut)
async def check_proxy(proxy_id: int, _: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")):
    """The proxy asked for the address the services see through it, and its country."""
    p = await s.get(Proxy, proxy_id)
    if p is None:
        raise HTTPException(404, "Прокси не найден")
    url = outbound.address(p.protocol, p.host, p.port, p.login, decrypt(p.password_enc) if p.password_enc else None)
    t0 = time.monotonic()
    status, error = None, None
    try:
        async with httpx.AsyncClient(proxy=url, timeout=15) as c:
            r = await c.get(CHECK_URL)
        status = r.status_code
        r.raise_for_status()
        data = r.json()
        p.ip, p.country_code, p.check_ok, p.check_error = data.get("ip"), (data.get("country") or None), True, None
    except (httpx.HTTPError, ValueError, RuntimeError, OSError) as e:
        error = redact_proxy_url(f"{type(e).__name__}: {e}")[:300]
        p.check_ok, p.check_error = False, error
    p.checked_at = utcnow()
    outbound.record(service="ipinfo", method="GET", host="ipinfo.io", path="/json", elapsed_s=time.monotonic() - t0,
                    status=status, error=error, proxy_id=p.id)
    await s.commit()
    return _out(p)


@router.put("/proxies/services/{service}", status_code=204)
async def service_proxy(service: str, body: ProxyChoice, _: User = Depends(admin_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    if service not in outbound.SERVICE_NAMES:
        raise HTTPException(404, "Нет такого сервиса")
    await outbound_journal.unbind(s, service)
    if body.proxy_id is not None:
        if await s.get(Proxy, body.proxy_id) is None:
            raise HTTPException(404, "Прокси не найден")
        s.add(ServiceProxy(service=service, proxy_id=body.proxy_id))
    await s.commit()
    outbound.changed()


@router.put("/proxies/accounts/{connection_id}", status_code=204)
async def account_proxy(connection_id: int, body: ProxyChoice, _: User = Depends(admin_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    c = await s.get(IntegrationConnection, connection_id)
    if c is None:
        raise HTTPException(404, "Подключение не найдено")
    if body.proxy_id is not None and await s.get(Proxy, body.proxy_id) is None:
        raise HTTPException(404, "Прокси не найден")
    c.proxy_id = body.proxy_id
    await s.commit()
    outbound.changed()


# --- the journal ------------------------------------------------------------------------------------------------

class OutboundSummaryRow(Schema):
    key: str  # the service, the proxy's id or the purpose
    requests: int
    errors: int  # an error, or a status of 400 and over
    limited: int  # 429: a limit of the service reached
    avg_ms: int
    p95_ms: int
    last_at: datetime | None


class OutboundSummaryOut(Schema):
    hours: int
    services: list[OutboundSummaryRow]
    proxies: list[OutboundSummaryRow]
    purposes: list[OutboundSummaryRow]


async def _grouped(s: AsyncSession, column: Literal["service", "proxy_id", "purpose"], since: datetime, limit: int) -> list[OutboundSummaryRow]:
    return [OutboundSummaryRow(key=r.key, requests=r.n, errors=r.errors, limited=r.limited, avg_ms=r.avg_ms, p95_ms=r.p95_ms,
                               last_at=r.last_at) for r in await outbound_journal.grouped(s, column, since, limit)]


@router.get("/outbound/summary", response_model=OutboundSummaryOut)
async def summary(hours: int = Query(24, ge=1, le=24 * outbound.KEEP_DAYS), _: User = Depends(admin_user),
                  s: AsyncSession = Depends(get_session, scope="function")):
    await outbound.flush()  # what was just made is counted too
    since = utcnow() - timedelta(hours=hours)
    return OutboundSummaryOut(hours=hours, services=await _grouped(s, "service", since, 50),
                      proxies=await _grouped(s, "proxy_id", since, 50),
                      purposes=await _grouped(s, "purpose", since, 30))


class OutboundRequestOut(Schema):
    id: int
    started_at: datetime
    service: str
    method: str
    host: str
    path: str
    purpose: str | None
    auth: str | None
    connection_id: int | None
    proxy_id: int | None
    status: int | None
    error: str | None
    elapsed_ms: int
    bytes: int | None
    process: str | None


class RequestsOut(Schema):
    items: list[OutboundRequestOut]
    more: bool


@router.get("/outbound/requests", response_model=RequestsOut)
async def requests_list(
    service: str | None = None, outcome: Literal["ok", "error", "limited"] | None = None,
    proxy_id: int | None = None, connection_id: int | None = None, purpose: str | None = None,
    before: int | None = None, limit: int = Query(100, ge=1, le=500),
    _: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function"),
):
    await outbound.flush()
    rows = await outbound_journal.requests(s, service=service, outcome=outcome, proxy_id=proxy_id,
                                           connection_id=connection_id, purpose=purpose, before=before, limit=limit + 1)
    return RequestsOut(items=[OutboundRequestOut.model_validate(r, from_attributes=True) for r in rows[:limit]],
                       more=len(rows) > limit)
