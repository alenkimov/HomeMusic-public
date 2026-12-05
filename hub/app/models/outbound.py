"""The Hub's requests to the outside: the proxies, their journal, how the services answer."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class Proxy(Base):
    """A proxy the Hub's requests to outside services may go through (`app.outbound`): of an account
    (`IntegrationConnection.proxy_id`) or of a whole service (`ServiceProxy`)."""

    __tablename__ = "proxies"
    __table_args__ = (
        CheckConstraint("port BETWEEN 1 AND 65535"),
        CheckConstraint("protocol IN ('http', 'https', 'socks5', 'socks5h')"),
        UniqueConstraint("host", "port", "login", postgresql_nulls_not_distinct=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str | None] = mapped_column(String(100))
    protocol: Mapped[str] = mapped_column(String(10), default="http", server_default="http")
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    login: Mapped[str | None] = mapped_column(String(255))
    password_enc: Mapped[str | None] = mapped_column(Text)  # `app.security.encrypt`
    # what the last check saw (`POST /api/admin/proxies/{id}/check`): the address the services see, its country
    ip: Mapped[str | None] = mapped_column(String(64))
    country_code: Mapped[str | None] = mapped_column(String(2))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    check_ok: Mapped[bool | None] = mapped_column(Boolean)
    check_error: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ServiceProxy(Base):
    """Every request to a service without an account of its own proxy goes through this one."""

    __tablename__ = "service_proxies"

    service: Mapped[str] = mapped_column(String(32), primary_key=True)
    proxy_id: Mapped[int] = mapped_column(ForeignKey("proxies.id", ondelete="CASCADE"), index=True)


class OutboundRequest(Base):
    """A request of the Hub to an outside service (`app.outbound`): kept `outbound.KEEP_DAYS`. No body, no values
    of the query — only its names: tokens and keys travel there."""

    __tablename__ = "outbound_requests"
    __table_args__ = (
        Index("ix_outbound_requests_service_at", "service", "started_at"),
        Index("ix_outbound_requests_proxy_at", "proxy_id", "started_at"),
        Index("ix_outbound_requests_connection_at", "connection_id", "started_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    service: Mapped[str] = mapped_column(String(32))
    method: Mapped[str] = mapped_column(String(10))
    host: Mapped[str] = mapped_column(String(255))
    path: Mapped[str] = mapped_column(String(500))  # with the names of its query, not the values
    purpose: Mapped[str | None] = mapped_column(String(100))  # the job, the page, the loop it was made for
    auth: Mapped[str | None] = mapped_column(String(10))  # "account" | "key" | None
    connection_id: Mapped[int | None] = mapped_column(ForeignKey("integration_connections.id", ondelete="SET NULL"))
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxies.id", ondelete="SET NULL"))
    status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(300))
    elapsed_ms: Mapped[int] = mapped_column(Integer)
    bytes: Mapped[int | None] = mapped_column(BigInteger)
    process: Mapped[str | None] = mapped_column(String(10))  # «api» | «worker» | «all»


class ServiceCheck(Base):
    """What a check of an outside service found (`app.checks`): the real work of the Hub (`source` «live»: a
    download, a catalog page, a text found — a minute's worth in one row, `count`) or the nightly check of what the
    day did not show (`source` «probe»). Kept `checks.KEEP_DAYS`."""

    __tablename__ = "service_checks"
    __table_args__ = (Index("ix_service_checks_check_at", "check", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    check: Mapped[str] = mapped_column(String(64))  # «youtube.search», «spotify.album», «lyrics.lrclib»
    at: Mapped[datetime] = mapped_column(DateTime, index=True)
    ok: Mapped[bool] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(8))  # «live» | «probe»
    detail: Mapped[str | None] = mapped_column(String(300))  # what went wrong, or what was found
    elapsed_ms: Mapped[int | None] = mapped_column(Integer)
    count: Mapped[int] = mapped_column(Integer, default=1)


class ServiceShape(Base):
    """The fields a service's answers came with (`app.checks.paths`), each with when it was last there and how many
    answers had been seen then: a field no answer has had for a while is one the service stopped sending."""

    __tablename__ = "service_shapes"

    check: Mapped[str] = mapped_column(String(64), primary_key=True)
    seen: Mapped[int] = mapped_column(Integer, default=0)  # answers looked at
    paths: Mapped[dict[str, Any]] = mapped_column(default=dict)  # path -> [last seen (iso), `seen` then]
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
