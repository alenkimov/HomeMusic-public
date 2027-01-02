"""Scoped Personal Access Tokens (`hm_pat_...`) and shared user-snapshot cache helpers."""

from __future__ import annotations

import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounts import API_TOKEN_SCOPES, ApiToken, User, UserRole
from app.security import hash_token

log = logging.getLogger(__name__)

PAT_PREFIX = "hm_pat_"
PAT_PREFIX_LEN = 13
ALLOWED_SCOPES: tuple[str, ...] = API_TOKEN_SCOPES
DEFAULT_SCOPES: tuple[str, ...] = ("ext:audio",)
MAX_TOKENS_PER_USER = 25
MAX_EXPIRES_DAYS = 3650
PAT_LAST_USED_EVERY = timedelta(minutes=5)
PAT_CACHE_TTL_S = 60.0
PAT_CACHE_MAX = 2048


@dataclass(frozen=True, slots=True)
class UserSnapshot:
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
    session_idle_days: int


@dataclass(slots=True)
class _CachedPat:
    token_id: int
    user_id: int
    scopes: tuple[str, ...]
    expires_at: datetime | None
    last_used_at: datetime | None
    cached_at_mono: float
    user: UserSnapshot


_pat_cache: OrderedDict[str, _CachedPat] = OrderedDict()


def utcnow_aware() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def snapshot_user(user: User) -> UserSnapshot:
    return UserSnapshot(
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
        session_idle_days=user.session_idle_days,
    )


def user_from_snapshot(snap: UserSnapshot) -> User:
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
        session_idle_days=snap.session_idle_days,
    )


def clear_cache() -> None:
    _pat_cache.clear()


def invalidate_cache(*, user_id: int | None = None, token_hash: str | None = None) -> None:
    if token_hash is not None:
        _pat_cache.pop(token_hash, None)
    if user_id is not None:
        for key in [k for k, entry in _pat_cache.items() if entry.user_id == user_id]:
            _pat_cache.pop(key, None)
    if user_id is None and token_hash is None:
        _pat_cache.clear()


def _store_cached_pat(
    token_hash: str,
    token_id: int,
    scopes: tuple[str, ...],
    expires_at: datetime | None,
    last_used_at: datetime | None,
    user: User,
    now_mono: float,
) -> None:
    if token_hash not in _pat_cache and len(_pat_cache) >= PAT_CACHE_MAX:
        expired = [k for k, v in _pat_cache.items() if now_mono - v.cached_at_mono >= PAT_CACHE_TTL_S]
        for k in expired:
            _pat_cache.pop(k, None)
        while len(_pat_cache) >= PAT_CACHE_MAX:
            _pat_cache.popitem(last=False)
    _pat_cache[token_hash] = _CachedPat(
        token_id=token_id,
        user_id=user.id,
        scopes=scopes,
        expires_at=expires_at,
        last_used_at=last_used_at,
        cached_at_mono=now_mono,
        user=snapshot_user(user),
    )
    _pat_cache.move_to_end(token_hash)


def generate_pat() -> tuple[str, str, str]:
    """Return `(plaintext_token, display_prefix, sha256_hash)`."""
    token = f"{PAT_PREFIX}{secrets.token_urlsafe(32)}"
    return token, token[:PAT_PREFIX_LEN], hash_token(token)


def validate_scopes(raw: Sequence[str] | None) -> list[str]:
    if raw is None:
        return list(DEFAULT_SCOPES)
    deduped: list[str] = []
    for scope in raw:
        cleaned = scope.strip()
        if cleaned not in ALLOWED_SCOPES:
            raise HTTPException(400, f"Неизвестное право ключа доступа: {cleaned}")
        if cleaned not in deduped:
            deduped.append(cleaned)
    if not deduped:
        raise HTTPException(400, "Нужно указать хотя бы одно право для ключа доступа")
    return deduped


async def list_tokens(s: AsyncSession, user_id: int) -> list[ApiToken]:
    now = utcnow_aware()
    rows = await s.scalars(
        select(ApiToken)
        .where(
            ApiToken.user_id == user_id,
            or_(ApiToken.expires_at.is_(None), ApiToken.expires_at > now),
        )
        .order_by(ApiToken.created_at.desc(), ApiToken.id.desc())
    )
    return list(rows.all())


async def create_token(
    s: AsyncSession,
    user: User,
    *,
    name: str,
    expires_in_days: int | None = None,
    scopes: Sequence[str] | None = None,
) -> tuple[ApiToken, str]:
    cleaned_name = name.strip()
    if not cleaned_name:
        raise HTTPException(400, "Укажите название ключа доступа")
    if len(cleaned_name) > 80:
        raise HTTPException(400, "Название ключа не должно быть длиннее 80 символов")
    validated_scopes = validate_scopes(scopes)
    if expires_in_days is not None and not (1 <= expires_in_days <= MAX_EXPIRES_DAYS):
        raise HTTPException(400, f"Срок действия должен быть от 1 до {MAX_EXPIRES_DAYS} дней")

    now = utcnow_aware()
    active_count = int(
        await s.scalar(
            select(func.count(ApiToken.id)).where(
                ApiToken.user_id == user.id,
                or_(ApiToken.expires_at.is_(None), ApiToken.expires_at > now),
            )
        )
        or 0
    )
    if active_count >= MAX_TOKENS_PER_USER:
        raise HTTPException(409, f"Можно хранить не более {MAX_TOKENS_PER_USER} активных ключей доступа")

    plaintext, prefix, token_hash = generate_pat()
    expires_at = (now + timedelta(days=expires_in_days)) if expires_in_days is not None else None
    row = ApiToken(
        user_id=user.id,
        name=cleaned_name,
        token_prefix=prefix,
        token_hash=token_hash,
        scopes=validated_scopes,
        created_at=now,
        expires_at=expires_at,
    )
    s.add(row)
    await s.commit()
    await s.refresh(row)
    log.info(
        "api_token created user_id=%s token_id=%s prefix=%s name=%r scopes=%s expires_at=%s",
        user.id,
        row.id,
        row.token_prefix,
        row.name,
        row.scopes,
        row.expires_at.isoformat() if row.expires_at else None,
    )
    return row, plaintext


async def revoke_token(s: AsyncSession, user_id: int, token_id: int) -> str:
    deleted = (
        await s.execute(
            delete(ApiToken)
            .where(ApiToken.id == token_id, ApiToken.user_id == user_id)
            .returning(ApiToken.token_hash, ApiToken.token_prefix)
        )
    ).first()
    if deleted is None:
        raise HTTPException(404, "Ключ доступа не найден")
    token_hash, token_prefix = deleted
    await s.commit()
    invalidate_cache(user_id=user_id, token_hash=token_hash)
    log.info("api_token revoked user_id=%s token_id=%s prefix=%s", user_id, token_id, token_prefix)
    return token_hash


async def authenticate_bearer(s: AsyncSession, token: str) -> tuple[User, tuple[str, ...], int] | None:
    """Validate a `hm_pat_...` bearer token using the bounded 60s cache.

    Updates `ApiToken.last_used_at` at most once every 5 minutes and never modifies `User.last_seen_at`.
    """
    if not token.startswith(PAT_PREFIX):
        return None
    token_hash = hash_token(token)
    now = utcnow_aware()
    now_mono = time.monotonic()

    entry = _pat_cache.get(token_hash)
    if entry is not None:
        fresh = now_mono - entry.cached_at_mono < PAT_CACHE_TTL_S
        unexpired = entry.expires_at is None or entry.expires_at > now
        used_fresh = entry.last_used_at is not None and now - entry.last_used_at <= PAT_LAST_USED_EVERY
        if fresh and unexpired and used_fresh:
            _pat_cache.move_to_end(token_hash)
            return user_from_snapshot(entry.user), entry.scopes, entry.token_id
        _pat_cache.pop(token_hash, None)

    row = await s.scalar(select(ApiToken).where(ApiToken.token_hash == token_hash))
    if row is None:
        return None
    expires_at = _as_utc(row.expires_at)
    if expires_at is not None and expires_at <= now:
        return None

    user = await s.get(User, row.user_id)
    if user is None:
        return None

    last_used = _as_utc(row.last_used_at)
    if last_used is None or now - last_used > PAT_LAST_USED_EVERY:
        await s.execute(update(ApiToken).where(ApiToken.id == row.id).values(last_used_at=now))
        last_used = now
    await s.commit()

    scopes = tuple(str(sc) for sc in (row.scopes or ()))
    _store_cached_pat(token_hash, row.id, scopes, expires_at, last_used, user, now_mono)
    return user, scopes, row.id
