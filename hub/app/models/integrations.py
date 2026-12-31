"""The outside services a user connects: music services, ListenBrainz, Telegram."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

AuthStage = Literal["waiting", "validating", "connected", "failed"]  # a sign-in to a service in progress


IntegrationProvider = Literal["spotify", "yandex", "lastfm", "listenbrainz"]  # a service an account is connected to


class IntegrationConnection(Base):
    """A provider account owned by one Hub user, or a server-wide application key."""

    __tablename__ = "integration_connections"
    __table_args__ = (
        UniqueConstraint("provider", "owner_user_id", "subject"),
        CheckConstraint("NOT shared OR provider IN ('yandex', 'spotify', 'lastfm')"),
        CheckConstraint("owner_user_id IS NOT NULL OR provider = 'lastfm' OR "
                        "(provider = 'spotify' AND NOT shared AND state = 'unclaimed')"),
        Index("uq_integration_lastfm", "provider", unique=True, postgresql_where=text("provider = 'lastfm'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[IntegrationProvider] = mapped_column(String(20))
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subject: Mapped[str | None] = mapped_column(String(256))
    account: Mapped[str | None] = mapped_column(String(256))
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    retained: Mapped[bool] = mapped_column(Boolean, default=True)
    state: Mapped[str] = mapped_column(String(24), default="connected")
    plan: Mapped[str | None] = mapped_column(String(20))
    connected_at: Mapped[datetime | None] = mapped_column(DateTime)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    # the requests made with this account go through this proxy (`app.outbound`); none: the service's own, or direct
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxies.id", ondelete="SET NULL"), index=True)


class IntegrationCredential(Base):
    __tablename__ = "integration_credentials"

    connection_id: Mapped[int] = mapped_column(ForeignKey("integration_connections.id", ondelete="CASCADE"),
                                               primary_key=True)
    encrypted: Mapped[str] = mapped_column(Text)


class IntegrationAuthAttempt(Base):
    __tablename__ = "integration_auth_attempts"

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    stage: Mapped[AuthStage] = mapped_column(String(24), default="waiting")
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class ListenBrainzSync(Base):
    __tablename__ = "listenbrainz_sync"

    connection_id: Mapped[int] = mapped_column(ForeignKey("integration_connections.id", ondelete="CASCADE"),
                                               primary_key=True)
    sent_until: Mapped[datetime | None] = mapped_column(DateTime)


class TelegramAccount(Base):
    """A private chat paired with a Hub account using a single-use Start link."""

    __tablename__ = "telegram_accounts"
    __table_args__ = (UniqueConstraint("bot_id", "telegram_id", name="uq_telegram_accounts_identity"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    bot_id: Mapped[str] = mapped_column(String(32))
    telegram_id: Mapped[str | None] = mapped_column(String(32))
    name: Mapped[str | None] = mapped_column(String(128))
    link_digest: Mapped[str | None] = mapped_column(String(64), unique=True)
    link_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    photo: Mapped[bytes | None] = mapped_column(LargeBinary)
    photo_key: Mapped[str | None] = mapped_column(String(64))
    photo_checked_at: Mapped[datetime | None] = mapped_column(DateTime)


class TelegramGroup(Base):
    """A chat where the shared bot was made an administrator."""

    __tablename__ = "telegram_groups"
    __table_args__ = (UniqueConstraint("bot_id", "chat_id", name="uq_telegram_groups_chat"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    bot_id: Mapped[str] = mapped_column(String(32))
    chat_id: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16))  # group/supergroup/channel
    title: Mapped[str] = mapped_column(String(256))
    photo: Mapped[bytes | None] = mapped_column(LargeBinary)  # the chat's small picture (a JPEG)
    photo_key: Mapped[str | None] = mapped_column(String(64))


class TelegramRecentShare(Base):
    """Lightweight 7-day log of tracks shared to group Telegram chats so external chat bots can react."""

    __tablename__ = "telegram_recent_shares"
    __table_args__ = (Index("ix_telegram_recent_shares_chat_shared", "chat_id", "shared_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shared_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        index=True,
    )
    chat_id: Mapped[str] = mapped_column(String(32))
    sender_telegram_id: Mapped[str | None] = mapped_column(String(32))
    sender_username: Mapped[str | None] = mapped_column(String(128))
    ref: Mapped[str] = mapped_column(String(255))
    artist: Mapped[str] = mapped_column(String(512), default="", server_default="")
    title: Mapped[str] = mapped_column(String(512), default="", server_default="")
    open_url: Mapped[str | None] = mapped_column(String(1024))
