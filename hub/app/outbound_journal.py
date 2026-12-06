"""The outside requests as the admin looks at them: the proxies and what goes through which, the journal summed up by
service, proxy or purpose, a page of it."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from sqlalchemy import Row, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounts import User
from app.models.integrations import IntegrationConnection
from app.models.outbound import OutboundRequest, Proxy, ServiceProxy


async def proxies(s: AsyncSession) -> list[Proxy]:
    return list(await s.scalars(select(Proxy).order_by(Proxy.id)))


async def bound(s: AsyncSession) -> dict[str, int]:
    """The proxy each service goes through, of the ones bound to one."""
    return dict((await s.execute(select(ServiceProxy.service, ServiceProxy.proxy_id))).all())


async def accounts(s: AsyncSession) -> list[tuple[IntegrationConnection, str | None]]:
    """The kept sign-ins (Last.fm's go through no proxy) with their owners' names."""
    return [(c, owner) for c, owner in (await s.execute(
        select(IntegrationConnection, User.nd_username).outerjoin(User, User.id == IntegrationConnection.owner_user_id)
        .where(IntegrationConnection.retained.is_(True), IntegrationConnection.provider != "lastfm")
        .order_by(IntegrationConnection.provider, IntegrationConnection.id))).all()]


async def drop_proxy(s: AsyncSession, proxy_id: int) -> None:
    await s.execute(delete(Proxy).where(Proxy.id == proxy_id))


async def unbind(s: AsyncSession, service: str) -> None:
    await s.execute(delete(ServiceProxy).where(ServiceProxy.service == service))


async def grouped(s: AsyncSession, column: Literal["service", "proxy_id", "purpose"], since: datetime,
                  limit: int) -> list[Row]:
    """The requests since `since` by `column`: how many, with an error, limited (429), how fast, the last."""
    return list((await s.execute(text(f"""
        SELECT COALESCE({column}::text, '') AS key, count(*) AS n,
               count(*) FILTER (WHERE error IS NOT NULL OR status >= 400) AS errors,
               count(*) FILTER (WHERE status = 429) AS limited,
               COALESCE(avg(elapsed_ms), 0)::int AS avg_ms,
               COALESCE(percentile_cont(0.95) WITHIN GROUP (ORDER BY elapsed_ms), 0)::int AS p95_ms,
               max(started_at) AS last_at
        FROM outbound_requests WHERE started_at >= :since
        GROUP BY 1 ORDER BY n DESC LIMIT :limit
    """), {"since": since, "limit": limit})).all())  # `column` is one of ours


async def requests(s: AsyncSession, *, service: str | None, outcome: Literal["ok", "error", "limited"] | None,
                   proxy_id: int | None, connection_id: int | None, purpose: str | None, before: int | None,
                   limit: int) -> list[OutboundRequest]:
    """The latest requests first; `proxy_id` 0: the ones made direct."""
    q = select(OutboundRequest)
    if service:
        q = q.where(OutboundRequest.service == service)
    if outcome == "ok":
        q = q.where(OutboundRequest.error.is_(None), func.coalesce(OutboundRequest.status, 0) < 400)
    elif outcome == "error":
        q = q.where((OutboundRequest.error.is_not(None)) | (OutboundRequest.status >= 400))
    elif outcome == "limited":
        q = q.where(OutboundRequest.status == 429)
    if proxy_id is not None:
        q = q.where(OutboundRequest.proxy_id == proxy_id) if proxy_id else q.where(OutboundRequest.proxy_id.is_(None))
    if connection_id is not None:
        q = q.where(OutboundRequest.connection_id == connection_id)
    if purpose:
        q = q.where(OutboundRequest.purpose == purpose)
    if before is not None:
        q = q.where(OutboundRequest.id < before)
    return list(await s.scalars(q.order_by(OutboundRequest.id.desc()).limit(limit)))
