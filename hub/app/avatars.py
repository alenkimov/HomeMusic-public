"""User avatars and profile banners, with Telegram profile photos as the default avatar fallback."""

from __future__ import annotations

import io
from collections.abc import Iterable

from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounts import User
from app.models.integrations import TelegramAccount

AVATAR_PX = 256
BANNER_W = 1280
BANNER_H = 400
IMAGE_MAX_BYTES = 10 * 1024 * 1024


def avatar_url(user: User, tg_photo_key: str | None = None) -> str | None:
    if user.avatar_key:
        return f"/api/users/{user.id}/avatar?v={user.avatar_key}"
    if tg_photo_key:
        return f"/api/users/{user.id}/avatar?v=tg_{tg_photo_key}"
    return None


def banner_url(user: User) -> str | None:
    return f"/api/users/{user.id}/banner?v={user.banner_key}" if user.banner_key else None


def prepare_avatar(data: bytes) -> bytes:
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im = ImageOps.fit(im, (AVATAR_PX, AVATAR_PX), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def prepare_banner(data: bytes) -> bytes:
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im = ImageOps.fit(im, (BANNER_W, BANNER_H), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=86)
    return buf.getvalue()


async def load_tg_photo_keys(s: AsyncSession, user_ids: Iterable[int] | None = None) -> dict[int, str]:
    """Batch-load `{user_id: photo_key}` for linked Telegram accounts that have cached photos."""
    q = select(TelegramAccount.user_id, TelegramAccount.photo_key).where(
        TelegramAccount.telegram_id.is_not(None),
        TelegramAccount.photo.is_not(None),
        TelegramAccount.photo_key.is_not(None),
    )
    if user_ids is not None:
        ids = list(user_ids)
        if not ids:
            return {}
        q = q.where(TelegramAccount.user_id.in_(ids))
    rows = (await s.execute(q)).all()
    return {uid: key for uid, key in rows if key is not None}


async def load_tg_photo_key(s: AsyncSession, user_id: int) -> str | None:
    return (await load_tg_photo_keys(s, (user_id,))).get(user_id)


async def resolve_avatar_bytes(s: AsyncSession, user_id: int) -> bytes | None:
    img = await s.scalar(select(User.avatar_image).where(User.id == user_id))
    if img:
        return img
    return await s.scalar(
        select(TelegramAccount.photo).where(
            TelegramAccount.user_id == user_id,
            TelegramAccount.telegram_id.is_not(None),
        )
    )


async def resolve_banner_bytes(s: AsyncSession, user_id: int) -> bytes | None:
    return await s.scalar(select(User.banner_image).where(User.id == user_id))
