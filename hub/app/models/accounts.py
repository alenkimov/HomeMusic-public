"""Who uses the Hub: users, their sessions and invites, what they searched for, what their AI cost."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow

# The words some columns hold, one of a few each: the API says them as they are
RecentKind = Literal["query", "track", "album", "artist"]  # a line of the search's «Недавнее»
UserRole = Literal["admin", "moderator", "user"]
EmailCodePurpose = Literal["register", "bind", "reset"]
ApiTokenScope = Literal["ext:audio", "ext:social"]
API_TOKEN_SCOPES: tuple[str, ...] = ("ext:audio", "ext:social")


def _utcnow_aware() -> datetime:
    return datetime.now(UTC)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    nd_username: Mapped[str] = mapped_column(Text)
    nd_password_enc: Mapped[str] = mapped_column(Text)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    role: Mapped[UserRole] = mapped_column(String(16), default="user", server_default="user")
    permissions: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    # Per-user quota overrides: None = role default, 0 = unlimited
    quota_tracks: Mapped[int | None] = mapped_column(Integer)
    quota_download_gb: Mapped[float | None] = mapped_column(Float)
    quota_upload_gb: Mapped[float | None] = mapped_column(Float)
    quota_upload_files: Mapped[int | None] = mapped_column(Integer)
    quota_tg_share_tracks: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # the confirmed email the account registered with (lower case): sign-in by it, too
    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    tg_with_lyrics: Mapped[bool] = mapped_column(Boolean, default=False)  # send the track's text with it by default
    # Social profile
    bio: Mapped[str | None] = mapped_column(String(240))
    avatar_image: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    avatar_key: Mapped[str | None] = mapped_column(String(16))
    banner_image: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    banner_key: Mapped[str | None] = mapped_column(String(16))
    show_stats: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    show_playlists: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    show_online: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    session_idle_days: Mapped[int] = mapped_column(Integer, default=90, server_default="90")


# Match Navidrome's ASCII case folding.
ND_USERNAME_KEY = func.lower(User.nd_username.collate("C"))


Index("uq_users_nd_username_key", ND_USERNAME_KEY, unique=True)


def nd_username_key(name: str) -> str:
    return name.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))


class SearchHistory(Base):
    """«Недавнее» of the search, shared by the account's browsers and the embedded app: what was opened from the
    results — a track, an album, an artist — and the queries asked for with Enter. What is merely typed is not kept."""

    __tablename__ = "search_history"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    # one line per thing: "q:<the query, casefolded>" or "<kind>:<ref>"
    key: Mapped[str] = mapped_column(String(1024), primary_key=True)
    kind: Mapped[RecentKind] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(512))  # the query itself, or the name of what was opened
    subtitle: Mapped[str | None] = mapped_column(String(512), nullable=True)  # whose it is
    ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cover_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    link: Mapped[str | None] = mapped_column(String(512), nullable=True)  # the page of the app a tap opens
    searched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Invite(Base):
    """One-time registration code the admin hands to a person (FR-1: accounts only by invitation)."""

    __tablename__ = "invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)  # normalized: upper case, no dashes
    note: Mapped[str] = mapped_column(String(128), default="")  # who it is for
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)
    used_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class EmailCode(Base):
    """A one-time code sent to an email for registration, address binding, or password reset."""

    __tablename__ = "email_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), index=True)  # lower case
    purpose: Mapped[str] = mapped_column(String(24), default="register", server_default="register")
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))  # HMAC of the email, purpose, and the code
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)  # wrong codes typed
    used_at: Mapped[datetime | None] = mapped_column(DateTime)


class AiUsage(Base):
    """Every paid AI call: the admin's spending report. `user_id` None: the Hub's own work, nobody asked for it
    (`tidy` — «Наведение порядка»)."""

    __tablename__ = "ai_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # mix / tidy
    task: Mapped[str | None] = mapped_column(String(32), index=True)
    batch_size: Mapped[int | None] = mapped_column(Integer)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the cookie token
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now())
    platform: Mapped[str | None] = mapped_column(String(24))
    device_name: Mapped[str | None] = mapped_column(String(120))
    client_label: Mapped[str | None] = mapped_column(String(120))
    location_label: Mapped[str | None] = mapped_column(String(64))


class UserPasskey(Base):
    """FIDO2 / WebAuthn discoverable credential (Face ID, Touch ID, Windows Hello, password manager)."""

    __tablename__ = "user_passkeys"

    id: Mapped[str] = mapped_column(String(512), primary_key=True)  # unpadded Base64URL credential ID
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    sign_count: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(128))
    aaguid: Mapped[str | None] = mapped_column(String(64))
    transports: Mapped[list[str]] = mapped_column(JSONB, default=list)
    device_type: Mapped[str] = mapped_column(String(32), default="multiDevice")
    backed_up: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)


class AuthChallenge(Base):
    """Short-lived single-use WebAuthn challenges, native iOS handoffs, and Telegram login/reset challenges."""

    __tablename__ = "auth_challenges"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 hex of raw challenge or handoff token
    kind: Mapped[str] = mapped_column(String(32))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    rp_id: Mapped[str | None] = mapped_column(String(255))
    origin: Mapped[str | None] = mapped_column(String(512))
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class ApiToken(Base):
    """Scoped Personal Access Token (`Authorization: Bearer hm_pat_...`) for external apps and bots."""

    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    token_prefix: Mapped[str] = mapped_column(String(20))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[list[str]] = mapped_column(JSONB, default=lambda: ["ext:audio"])
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow_aware)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
